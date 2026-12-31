"""The checked settings (``Config``) and where they come from.

1. ``<data>/settings.yml`` and ``secrets.yml``, once they exist (see ``settings.py``).
2. Before that, the Docker values (environment variables). The service copies them into the
   two files at its first start; from then on Docker values are ignored, except the few that
   are needed before the files can be read: DATA_DIR, PUID, PGID and TZ.

Both go through the checks in ``options.py``. Every problem is collected and reported
together, so a user sees all mistakes at once. Secret values (the token, the notify URL, the
AI key) never appear in error messages, ``repr`` or the startup summary.

AI on / AI off: the AI is on when ``AI_BASE_URL`` and ``AI_MODEL`` are both set, and off
when neither is. Without AI, everything except the AI-only features (clean-up, AI tags)
works the same.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import settings as files
from .ai_extra import holds
from .history import ADMIN, SETTINGS_CHANGED, ActivityLog, note_change
from .mealie import LeaveAlone
from .plain_words import shown
from .options import (ADMIN_GROUPS, ADMIN_KEYS, AI_UNAVAILABLE_MODES, BY_KEY, DRY_PARTS, FILE_KEYS, LOG_LEVELS, NOTIFY_EVENTS, NOTIFY_GROUPINGS,  # noqa: F401
                      NOTIFY_LEVELS, NOTIFY_SWITCHES, OPTIONS, PARSERS, SECRET_KEYS, TAG_CLEANUP_MODES,
                      ConfigError, Option, as_text, can_be_sent, check, default, unseen)
from .people import SETTINGS
from .state import data_dir_used


class NotSetUp(ConfigError):
    """Only the Mealie address and/or the token are missing: the web page asks for them.

    ``start``: the other values that were given, as text, to save with the answers. It can hold
    secrets: never log it.
    """

    def __init__(self, problems: list[str], where: str = "", start: Mapping[str, str] | None = None):
        super().__init__(problems, where)
        self.start = dict(start or {})


@dataclass(frozen=True)
class Config:
    """The defaults come from ``options.py``."""

    mealie_url: str
    token: str = field(repr=False)
    token_source: str = "MEALIE_TOKEN"
    poll_seconds: int = default("POLL_SECONDS")
    settle_seconds: int = default("SETTLE_SECONDS")
    stale_seconds: int = default("STALE_SECONDS")
    parser: str = default("PARSER")
    min_confidence: float = default("MIN_CONFIDENCE")
    create_foods: str = default("CREATE_FOODS")
    food_names: str = default("FOOD_NAMES")
    my_food_names: str = default("MY_FOOD_NAMES")
    rename_foods: bool = default("RENAME_FOODS")
    new_foods_per_recipe: int = default("NEW_FOODS_PER_RECIPE")
    new_foods_per_day: int = default("NEW_FOODS_PER_DAY")
    ai_foods: bool = default("AI_FOODS")
    split_two_foods: bool = default("SPLIT_TWO_FOODS")
    ranges: str = default("RANGES")
    review_tag: str = default("REVIEW_TAG")
    done_tag: str = default("DONE_TAG")
    backfill: bool = default("BACKFILL")
    dry_run: bool = default("DRY_RUN")
    dry_run_parts: str = default("DRY_RUN_PARTS")
    notify_url: str = field(default="", repr=False)
    data_dir: Path = Path("/data")
    log_level: str = default("LOG_LEVEL")
    cleanup: bool = default("CLEANUP")
    ai_base_url: str = default("AI_BASE_URL")
    ai_model: str = default("AI_MODEL")
    ai_api_key: str = field(default="", repr=False)
    ai_key_source: str = ""
    ai_timeout_seconds: int = default("AI_TIMEOUT_SECONDS")
    ai_max_tokens: int = default("AI_MAX_TOKENS")
    ai_context: int = default("AI_CONTEXT")
    ai_extra: str = default("AI_EXTRA")
    ai_tag: str = default("AI_TAG")
    ai_unavailable: str = default("AI_UNAVAILABLE")
    ai_wait_hours: int = default("AI_WAIT_HOURS")
    ai_catch_up: bool = default("AI_CATCH_UP")
    ai_alert_minutes: int = default("AI_ALERT_MINUTES")
    ai_during_dry_run: bool = default("AI_DURING_DRY_RUN")
    ai_helper_url: str = field(default="", repr=False)
    ai_helper_key: str = field(default="", repr=False)
    ai_helper_done_minutes: int = default("AI_HELPER_DONE_MINUTES")
    ai_tags: bool = default("AI_TAGS")
    tidy_without_ai_tags: bool = default("TIDY_WITHOUT_AI_TAGS")
    tag_cleanup: str = default("TAG_CLEANUP")
    notify_level: str = default("NOTIFY_LEVEL")
    notify_switches: dict = field(default_factory=lambda: {e: "auto" for e in NOTIFY_EVENTS})
    notify_grouping: str = default("NOTIFY_GROUPING")
    notify_summary: bool = default("NOTIFY_SUMMARY")
    notify_summary_time: str = default("NOTIFY_SUMMARY_TIME")
    notify_people: bool = default("NOTIFY_PEOPLE")
    notify_servers: str = default("NOTIFY_SERVERS")
    mealie_link: str = default("MEALIE_LINK")
    mealie_link_use: str = default("MEALIE_LINK_USE")
    mealie_link_home: str = default("MEALIE_LINK_HOME")
    mealie_backup: str = default("MEALIE_BACKUP")
    mealie_backup_time: str = default("MEALIE_BACKUP_TIME")
    mealie_backup_keep: int = default("MEALIE_BACKUP_KEEP")
    mealie_backup_check: bool = default("MEALIE_BACKUP_CHECK")
    public_address: str = default("PUBLIC_ADDRESS")
    trusted_proxy: str = default("TRUSTED_PROXY")
    signin_tries: int = default("SIGNIN_TRIES")
    signin_wait_minutes: int = default("SIGNIN_WAIT_MINUTES")
    remember_days: int = default("REMEMBER_DAYS")
    approve_all: str = default("APPROVE_ALL")
    leave_alone_tag: str = default("LEAVE_ALONE_TAG")
    archive_tag: str = default("ARCHIVE_TAG")
    only_tag: str = default("ONLY_TAG")
    only_users: str = default("ONLY_USERS")
    undo_days: int = default("UNDO_DAYS")
    keep_author: bool = default("KEEP_AUTHOR")
    update_check: bool = default("UPDATE_CHECK")
    recipes_per_check: int = default("RECIPES_PER_CHECK")
    attempts_per_recipe: int = default("ATTEMPTS_PER_RECIPE")
    self_test_minutes: int = default("SELF_TEST_MINUTES")
    step_times: bool = default("STEP_TIMES")
    link_steps: bool = default("LINK_STEPS")
    measure_steps: bool = default("MEASURE_STEPS")
    measure_lines: str = default("MEASURE_LINES")
    measure_lines_always: bool = default("MEASURE_LINES_ALWAYS")
    measure_note: bool = default("MEASURE_NOTE")
    measure_other: bool = default("MEASURE_OTHER")
    measure_add: str = default("MEASURE_ADD")
    measure_smaller: bool = default("MEASURE_SMALLER")
    measure_bigger: bool = default("MEASURE_BIGGER")
    measure_weights: bool = default("MEASURE_WEIGHTS")
    measure_volumes: bool = default("MEASURE_VOLUMES")
    measure_temperatures: bool = default("MEASURE_TEMPERATURES")
    measure_lengths: bool = default("MEASURE_LENGTHS")
    measure_grams: bool = default("MEASURE_GRAMS")
    bakers_percent: bool = default("BAKERS_PERCENT")
    cleanup_level: str = default("CLEANUP_LEVEL")
    cleanup_links: bool = default("CLEANUP_LINKS")
    cleanup_keep_clear: bool = default("CLEANUP_KEEP_CLEAR")
    cleanup_auto: bool = default("CLEANUP_AUTO")
    step_names: str = default("STEP_NAMES")
    step_sections: bool = default("STEP_SECTIONS")
    easy: bool = default("EASY")
    easy_for: str = default("EASY_FOR")
    easy_name: str = default("EASY_NAME")
    easy_tag: str = default("EASY_TAG")
    easy_cookbook: str = default("EASY_COOKBOOK")
    easy_style: str = default("EASY_STYLE")
    easy_times: bool = default("EASY_TIMES")
    easy_breaks: bool = default("EASY_BREAKS")
    easy_words: bool = default("EASY_WORDS")
    easy_check: bool = default("EASY_CHECK")
    easy_sync: str = default("EASY_SYNC")
    easy_sync_where: str = default("EASY_SYNC_WHERE")
    title_remove_words: str = default("TITLE_REMOVE_WORDS")
    title_remove_where: str = default("TITLE_REMOVE_WHERE")
    title_tidy: bool = default("TITLE_TIDY")
    title_apply: str = default("TITLE_APPLY")

    @property
    def title_phrases(self) -> list[str]:
        """The words to take out of recipe names; empty = none."""
        return [p for p in self.title_remove_words.split(", ") if p]

    @property
    def titles_on(self) -> bool:
        return bool(self.title_phrases or self.title_tidy)

    @property
    def easy_notes(self) -> tuple[str, ...]:
        """What ``easy_notes.add`` puts above the steps of a new copy."""
        return (("times",) if self.easy_times else ()) + (("breaks",) if self.easy_breaks else ()) + (("words",) if self.easy_words else ()) + (("check",) if self.easy_check else ())

    @property
    def leave_alone_tags(self) -> LeaveAlone:
        """For ``MealieClient`` and ``writer.left_alone_by``."""
        return LeaveAlone(self.leave_alone_tag, self.archive_tag)

    @property
    def own_tags(self) -> tuple[str, ...]:
        """Companion's own tags: the AI never uses them, and tidying never touches them."""
        return (self.ai_tag, self.review_tag, self.leave_alone_tag) + ((self.easy_tag,) if self.easy else ()) + ((self.only_tag,) if self.only_tag else ()) + ((self.done_tag,) if self.done_tag else ()) + ((self.archive_tag,) if self.archive_tag else ())

    @property
    def dry_parts(self) -> tuple[str, ...]:
        """The parts that only show what they would do: all of them in a dry run, else those of DRY_RUN_PARTS."""
        return tuple(p for p in DRY_PARTS if self.dry_run or p in self.dry_run_parts.split(", "))

    def part(self, name: str) -> "Config":
        """These settings for one part of DRY_PARTS: ``dry_run`` says whether that part is in a dry run. What a person starts for ingredients
        does the measurements in one go: those are left out while only they are in one."""
        dry = self.dry_parts
        off = {"measure_steps": False, "measure_lines": "off", "measure_note": False, "step_times": False, "link_steps": False, "bakers_percent": False}
        return replace(self, dry_run=name in dry, **(off if name == "ingredients" and name not in dry and "measurements" in dry else {}))

    @property
    def only_some(self) -> bool:
        """True when Companion by itself works on only some recipes: ``writer.not_chosen`` says which not."""
        return bool(self.only_tag or self.only_users)

    @property
    def ai_on(self) -> bool:
        """True when an AI endpoint is set up (AI_BASE_URL and AI_MODEL)."""
        return bool(self.ai_base_url and self.ai_model)

    @property
    def makes_foods(self) -> bool:
        return self.create_foods != "off"

    @property
    def tidies_tags(self) -> bool:
        """The service tidies tags by itself. (By a list that someone checked, which is in tags.yml.)"""
        return self.tag_cleanup != "off" and (self.ai_tags or self.tidy_without_ai_tags)

    @property
    def uses_ai(self) -> bool:
        """True when something is switched on that asks the AI about new recipes."""
        return (self.cleanup or self.ai_tags or self.step_names != "off"
                or (self.easy and self.easy_for == "new"))

    def value(self, key: str) -> Any:
        """The value of one option, by its name in settings.yml."""
        o = BY_KEY[key]
        return self.notify_switches.get(o.event, "auto") if o.event else getattr(self, o.field)

    def values(self) -> dict[str, Any]:
        return {o.key: self.value(o.key) for o in OPTIONS}

    def secrets(self) -> list[str]:
        """Values that must never be logged."""
        from .notify import addresses
        urls = addresses(self.notify_url)
        return [s for s in (self.token, self.notify_url, *(url for url in urls if url != self.notify_url), self.ai_api_key, self.ai_helper_url,
                            self.ai_helper_key) if s]

    def summary(self) -> dict[str, str]:
        """Safe description for the startup log and the `config` command."""
        notify = "off"
        if self.notify_url:
            from .notify import addresses
            notify = ", ".join(f"{urlsplit(url).scheme or '?'}://***" for url in addresses(self.notify_url)) + " (hidden)"
        return {
            "MEALIE_URL": self.mealie_url,
            "token": f"set, from {self.token_source}",
            "POLL_SECONDS": str(self.poll_seconds),
            "SETTLE_SECONDS": str(self.settle_seconds),
            "STALE_SECONDS": str(self.stale_seconds),
            "PARSER": self.parser,
            "MIN_CONFIDENCE": str(self.min_confidence),
            "CREATE_FOODS": self.create_foods,
            "FOOD_NAMES": self.food_names,
            "MY_FOOD_NAMES": self.my_food_names or "(none)",
            "RENAME_FOODS": str(self.rename_foods).lower(),
            "NEW_FOODS_PER_RECIPE": str(self.new_foods_per_recipe),
            "NEW_FOODS_PER_DAY": str(self.new_foods_per_day),
            "AI_FOODS": str(self.ai_foods).lower(),
            "SPLIT_TWO_FOODS": str(self.split_two_foods).lower(),
            "RANGES": self.ranges,
            "REVIEW_TAG": self.review_tag or "(off)",
            "DONE_TAG": self.done_tag or "(off)",
            "BACKFILL": str(self.backfill).lower(),
            "DRY_RUN": str(self.dry_run).lower(),
            "DRY_RUN_PARTS": self.dry_run_parts or "(none)",
            "NOTIFY_URL": notify,
            "DATA_DIR": str(self.data_dir),
            "LOG_LEVEL": self.log_level,
            "AI": f"on ({self.ai_model} at {self.ai_base_url})" if self.ai_on else "off",
            "AI_API_KEY": (f"set, from {self.ai_key_source}" + ("" if can_be_sent(self.ai_api_key) else ", but it can't be used")
                           if self.ai_api_key else "(none)"),
            "AI_TIMEOUT_SECONDS": str(self.ai_timeout_seconds),
            "AI_MAX_TOKENS": str(self.ai_max_tokens),
            "AI_CONTEXT": str(self.ai_context) if self.ai_context else "0 (the server's own)",
            "AI_EXTRA": self.ai_extra or "(none)",
            "CLEANUP": str(self.cleanup).lower(),
            "CLEANUP_LEVEL": self.cleanup_level,
            "CLEANUP_LINKS": str(self.cleanup_links).lower(),
            "CLEANUP_KEEP_CLEAR": str(self.cleanup_keep_clear).lower(),
            "CLEANUP_AUTO": str(self.cleanup_auto).lower(),
            "STEP_NAMES": self.step_names,
            "STEP_SECTIONS": str(self.step_sections).lower(),
            "EASY": str(self.easy).lower(),
            "EASY_FOR": self.easy_for,
            "EASY_NAME": self.easy_name,
            "EASY_TAG": self.easy_tag,
            "EASY_COOKBOOK": self.easy_cookbook or "(none)",
            "EASY_STYLE": self.easy_style,
            "EASY_TIMES": str(self.easy_times).lower(),
            "EASY_BREAKS": str(self.easy_breaks).lower(),
            "EASY_WORDS": str(self.easy_words).lower(),
            "EASY_CHECK": str(self.easy_check).lower(),
            "EASY_SYNC": self.easy_sync,
            "EASY_SYNC_WHERE": self.easy_sync_where,
            "TITLE_REMOVE_WORDS": self.title_remove_words or "(off)",
            "TITLE_REMOVE_WHERE": self.title_remove_where,
            "TITLE_TIDY": str(self.title_tidy).lower(),
            "TITLE_APPLY": self.title_apply,
            "AI_TAG": self.ai_tag or "(off)",
            "AI_UNAVAILABLE": self.ai_unavailable,
            "AI_WAIT_HOURS": str(self.ai_wait_hours),
            "AI_CATCH_UP": str(self.ai_catch_up).lower(),
            "AI_ALERT_MINUTES": str(self.ai_alert_minutes),
            "AI_DURING_DRY_RUN": str(self.ai_during_dry_run).lower(),
            "AI_HELPER_URL": "set (hidden)" if self.ai_helper_url else "off",
            "AI_HELPER_KEY": "set" if self.ai_helper_key else "(none)",
            "AI_HELPER_DONE_MINUTES": str(self.ai_helper_done_minutes),
            "AI_TAGS": str(self.ai_tags).lower(),
            "TAG_CLEANUP": self.tag_cleanup,
            "TIDY_WITHOUT_AI_TAGS": str(self.tidy_without_ai_tags).lower(),
            "NOTIFY_LEVEL": self.notify_level,
            **{f"NOTIFY_{e.upper()}": self.notify_switches.get(e, "auto") for e in NOTIFY_EVENTS},
            "NOTIFY_GROUPING": self.notify_grouping,
            "NOTIFY_SUMMARY": (f"on at {self.notify_summary_time}" if self.notify_summary else "off"),
            "NOTIFY_PEOPLE": str(self.notify_people).lower(),
            "NOTIFY_SERVERS": self.notify_servers or "(none)",
            "MEALIE_LINK": self.mealie_link or "(none)",
            "MEALIE_LINK_USE": self.mealie_link_use,
            "MEALIE_LINK_HOME": self.mealie_link_home or "(the Mealie address)",
            "MEALIE_BACKUP": (self.mealie_backup if self.mealie_backup == "off"
                              else f"{self.mealie_backup} at {self.mealie_backup_time}"),
            "MEALIE_BACKUP_KEEP": str(self.mealie_backup_keep) if self.mealie_backup_keep else "0 (all)",
            "MEALIE_BACKUP_CHECK": str(self.mealie_backup_check).lower(),
            "PUBLIC_ADDRESS": self.public_address or "(none)",
            "TRUSTED_PROXY": self.trusted_proxy or "(none)",
            "SIGNIN_TRIES": str(self.signin_tries),
            "SIGNIN_WAIT_MINUTES": str(self.signin_wait_minutes),
            "REMEMBER_DAYS": str(self.remember_days) if self.remember_days else "0 (off)",
            "APPROVE_ALL": self.approve_all,
            "UNDO_DAYS": str(self.undo_days) if self.undo_days else "0 (forever)",
            "LEAVE_ALONE_TAG": self.leave_alone_tag or "(off)",
            "ARCHIVE_TAG": self.archive_tag or "(off)",
            "ONLY_TAG": self.only_tag or "(off)",
            "ONLY_USERS": self.only_users or "(everyone)",
            "KEEP_AUTHOR": str(self.keep_author).lower(),
            "UPDATE_CHECK": str(self.update_check).lower(),
            "RECIPES_PER_CHECK": str(self.recipes_per_check),
            "ATTEMPTS_PER_RECIPE": str(self.attempts_per_recipe),
            "SELF_TEST_MINUTES": str(self.self_test_minutes),
            "STEP_TIMES": str(self.step_times).lower(),
            "LINK_STEPS": str(self.link_steps).lower(),
            "MEASURE_STEPS": str(self.measure_steps).lower(),
            "MEASURE_LINES": self.measure_lines,
            "MEASURE_LINES_ALWAYS": str(self.measure_lines_always).lower(),
            "MEASURE_NOTE": str(self.measure_note).lower(),
            "MEASURE_OTHER": str(self.measure_other).lower(),
            "MEASURE_ADD": self.measure_add,
            "MEASURE_SMALLER": str(self.measure_smaller).lower(),
            "MEASURE_BIGGER": str(self.measure_bigger).lower(),
            "MEASURE_WEIGHTS": str(self.measure_weights).lower(),
            "MEASURE_VOLUMES": str(self.measure_volumes).lower(),
            "MEASURE_TEMPERATURES": str(self.measure_temperatures).lower(),
            "MEASURE_LENGTHS": str(self.measure_lengths).lower(),
            "MEASURE_GRAMS": str(self.measure_grams).lower(),
            "BAKERS_PERCENT": str(self.bakers_percent).lower(),
        }


def data_dir_of(env: Mapping[str, str]) -> Path:
    return Path((env.get("DATA_DIR") or "").strip() or "/data")


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """The settings now: from the data folder, or from ``env`` (default: the process
    environment) while there is no settings.yml yet. Never writes anything."""
    env = os.environ if env is None else env
    data_dir = data_dir_of(env)
    if files.exists(data_dir):
        return load_saved(data_dir)
    return _from_docker(env, data_dir)


def load_saved(data_dir: Path) -> Config:
    """The settings in the data folder. A missing file is an error here, not a reason to look
    at the Docker values. Raises ConfigError, or Busy while someone else is saving."""
    values = files.read(data_dir)
    _foods_as_before(values, new=False)
    sources = {key: files.SECRETS_FILE for key in SECRET_KEYS}
    return _build(values, data_dir, sources, [], where=str(data_dir),
                  no_token=f"MEALIE_TOKEN in {files.SECRETS_FILE} is required (create an API token in Mealie)")


def _foods_as_before(values: dict[str, str], *, new: bool) -> None:
    """CREATE_FOODS was off until the food list came, and every settings.yml from after that says what it is. So nothing about it means:
    from before, and an update must not start to make foods there."""
    if not (values.get("CREATE_FOODS") or "").strip():
        values["CREATE_FOODS"] = default("CREATE_FOODS") if new else "off"


def _from_docker(env: Mapping[str, str], data_dir: Path) -> Config:
    problems: list[str] = []
    values = {o.key: env[o.key] for o in OPTIONS if env.get(o.key) is not None}
    sources = {key: key for key in SECRET_KEYS}
    failed_token = False
    for file_key, key in FILE_KEYS.items():
        path = (env.get(file_key) or "").strip()
        if not path:
            continue
        if (values.get(key) or "").strip():
            problems.append(f"Set {key} or {file_key}, not both")
            continue
        before = len(problems)
        values[key] = _read_secret_file(file_key, path, problems)
        sources[key] = f"{file_key} ({path})"
        failed_token |= key == "MEALIE_TOKEN" and len(problems) > before
    if files.secrets_path(data_dir).exists():
        # settings.yml was removed to start over: a secret that was saved later than the
        # Docker value must not be lost.
        for key, value in files.read_secrets(data_dir).items():
            if value.strip():
                values[key], sources[key] = value, files.SECRETS_FILE
    # (An installation from before the settings files, or one whose settings.yml was removed, has one of these.)
    _foods_as_before(values, new=not data_dir_used(data_dir) and not files.secrets_path(data_dir).exists())
    return _build(values, data_dir, sources, problems, no_token="" if failed_token else
                  "MEALIE_TOKEN or MEALIE_TOKEN_FILE is required (create an API token in Mealie)")


def _read_secret_file(name: str, path: str, problems: list[str]) -> str:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        problems.append(f"{name} {path} does not exist")
    except PermissionError:
        problems.append(f"{name} {path} cannot be read (check owner and permissions)")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(f"{name} {path} cannot be read ({type(exc).__name__})")
    else:
        if not value:
            problems.append(f"{name} {path} is empty")
        return value
    return ""


def _build(raw: Mapping[str, str], data_dir: Path, sources: Mapping[str, str], problems: list[str], *,
           no_token: str, where: str = "") -> Config:
    """Check every value, then the ones that depend on each other."""
    v: dict[str, Any] = {}
    bad: set[str] = set()
    for o in OPTIONS:
        try:
            v[o.key] = check(o, raw.get(o.key))
        except ValueError as exc:
            problems.append(str(exc))
            bad.add(o.key)
            v[o.key] = o.default

    missing: list[str] = []
    if not v["MEALIE_URL"] and "MEALIE_URL" not in bad:
        missing.append("MEALIE_URL is required (for example http://192.168.1.10:9925)")
    token, ai_key = v["MEALIE_TOKEN"], v["AI_API_KEY"]
    if not token and no_token:
        missing.append(no_token)
    for what, key in (("token", "MEALIE_TOKEN"), ("AI key", "AI_API_KEY")):
        if any(c.isspace() for c in v[key]):
            problems.append(f"The {what} from {sources[key]} contains spaces or line breaks; it should be one line")
    if v["STALE_SECONDS"] <= v["POLL_SECONDS"] and not bad & {"STALE_SECONDS", "POLL_SECONDS"}:
        problems.append(f"STALE_SECONDS ({v['STALE_SECONDS']}) must be longer than POLL_SECONDS ({v['POLL_SECONDS']})")

    others = ("LEAVE_ALONE_TAG", "ONLY_TAG", "REVIEW_TAG", "AI_TAG", "EASY_TAG")
    # DONE_TAG as LEAVE_ALONE_TAG, for one: a recipe would never be touched again after its ingredients
    for own, those in (("DONE_TAG", others), ("ARCHIVE_TAG", (*others, "DONE_TAG"))):
        from .tagsettings import name_key
        if v[own] and (same := [key for key in those if name_key(v[key] or "") == name_key(v[own])]):
            problems.append(f"{own} must be a tag of its own: it is the same as {same[0]}")
    if 0 < (v.get("AI_MAX_TOKENS") or 0) < 200:
        problems.append("AI_MAX_TOKENS must be 0 (Companion's own limits) or at least 200: no answer fits in less")
    if 0 < (v.get("AI_CONTEXT") or 0) < 2048:
        problems.append("AI_CONTEXT must be 0 (what the server has itself) or at least 2048: no question fits in less")
    elif v.get("AI_CONTEXT") and v["AI_CONTEXT"] <= (v.get("AI_MAX_TOKENS") or 0):
        problems.append("AI_CONTEXT must be more than AI_MAX_TOKENS: the question has to fit in it too")
    if len(ai_key) >= 8 and holds(v["AI_EXTRA"], ai_key):
        problems.append("AI_EXTRA must not hold the AI key: it is shown on the page")

    if v["AI_HELPER_KEY"] and not v["AI_HELPER_URL"] and "AI_HELPER_URL" not in bad:
        problems.append("AI_HELPER_KEY is set but AI_HELPER_URL is not; fill in the address or remove the key")

    # AI (optional). Both AI_BASE_URL and AI_MODEL, or neither.
    ai_url, ai_model = v["AI_BASE_URL"], v["AI_MODEL"]
    if "AI_BASE_URL" not in bad:
        if ai_url and not ai_model:
            problems.append("AI_MODEL is required when AI_BASE_URL is set (for example qwen3:8b)")
        if ai_model and not ai_url:
            problems.append("AI_BASE_URL is required when AI_MODEL is set (for example http://192.168.1.20:11434/v1)")
        if ai_key and not ai_url:
            problems.append("AI_API_KEY is set but AI_BASE_URL is not; set up the AI or remove the key")
        for key in ("AI_TAGS", "CLEANUP", "EASY"):
            if v[key] and not (ai_url and ai_model):
                problems.append(f"{key}=true needs the AI: set AI_BASE_URL and AI_MODEL, or set {key}=false")
        if v["STEP_NAMES"] != "off" and not (ai_url and ai_model):
            problems.append(f"STEP_NAMES={v['STEP_NAMES']} needs the AI: set AI_BASE_URL and AI_MODEL, or set "
                            "STEP_NAMES=off")
    if problems:
        raise ConfigError(missing + problems, where)
    if missing:
        raise NotSetUp(missing, where, raw)
    return Config(
        data_dir=data_dir,
        token_source=sources["MEALIE_TOKEN"],
        ai_key_source=sources["AI_API_KEY"] if ai_key else "",
        notify_switches={o.event: v[o.key] for o in OPTIONS if o.event},
        **{o.field: v[o.key] for o in OPTIONS if not o.event},
    )


# --- saving -----------------------------------------------------------------------------


def copy_docker_values(config: Config) -> bool:
    """First start: put the settings that came from Docker in the data folder, the token
    included. False if settings.yml is already there (it is never replaced here)."""
    with files.lock(config.data_dir):
        if files.exists(config.data_dir):
            return False
        files.write(config.data_dir, config.values())
        return True


def finish_setup(data_dir: Path, start: Mapping[str, str], *, url: str, token: str, dry_run: bool) -> Config:
    """First-start setup on the web page is done: save the answers with the values that were
    given already (``NotSetUp.start``, or the files if there are any by now)."""
    data_dir = Path(data_dir)
    with files.lock(data_dir):
        raw = files.read(data_dir) if files.exists(data_dir) else dict(start)
        _foods_as_before(raw, new=not files.exists(data_dir) and not data_dir_used(data_dir))
        raw.update(MEALIE_URL=url, MEALIE_TOKEN=token, DRY_RUN=as_text(dry_run))
        new = _build(raw, data_dir, {key: files.SECRETS_FILE for key in SECRET_KEYS}, [], no_token="no token")
        check_notify_url(new)
        files.write(data_dir, new.values())
        return new


def leftover_docker_values(env: Mapping[str, str], config: Config) -> tuple[list[str], list[str]]:
    """Docker values that are set but ignored now: (all of them, the ones that say something
    else than the files). The second list matters: someone may think DRY_RUN is on."""
    left, differ = [], []
    for key in (*BY_KEY, *FILE_KEYS):
        raw = (env.get(key) or "").strip()
        if not raw:
            continue
        left.append(key)
        if key in BY_KEY:
            try:
                same = check(BY_KEY[key], raw) == config.value(key)
            except ValueError:
                same = False
            if not same:
                differ.append(key)
    return left, differ


class SettingsChanged(Exception):
    """The files were changed since they were read; nothing was saved."""


# A saved secret belongs to one address. With a new address it must be entered again, or
# anyone who may change settings could send it to a server of their own.
_SECRET_FOR = {"MEALIE_URL": "MEALIE_TOKEN", "AI_BASE_URL": "AI_API_KEY", "AI_HELPER_URL": "AI_HELPER_KEY"}


def save_changes(data_dir: Path, changes: Mapping[str, Any], *, expected: files.Version | None = None,
                 only_check: bool = False) -> Config:
    """Check and save some settings (for the web page); the service uses them at its next check.

    ``expected`` is ``settings.version()`` from when the values were shown: if the files were
    changed since, nothing is saved (SettingsChanged). Raises ConfigError with every problem,
    Busy while someone else is saving. Nothing is saved unless everything is valid, or with
    ``only_check``. What changed goes in the history.
    """
    with files.lock(data_dir):
        if expected is not None and files.version(data_dir) != expected:
            raise SettingsChanged("The settings were changed somewhere else in the meantime. Load them again first.")
        old = load_saved(data_dir)
        problems = [f"unknown setting {key!r}" for key in changes if key not in BY_KEY]
        problems += [why for key, value in changes.items() if key in BY_KEY and (why := unseen(BY_KEY[key], value))]
        raw = {key: as_text(value) for key, value in old.values().items()}
        raw.update({key: as_text(value) for key, value in changes.items() if key in BY_KEY})
        for address, secret in _SECRET_FOR.items():
            if address not in changes or not old.value(secret) or secret in changes:
                continue
            try:
                same = check(BY_KEY[address], raw[address]) == old.value(address)
            except ValueError:
                continue  # reported below
            if not same:
                problems.append(f"{address} is changed, so {secret} must be entered again")
        new = _build(raw, Path(data_dir), {key: files.SECRETS_FILE for key in SECRET_KEYS}, problems,
                     no_token="MEALIE_TOKEN is required (create an API token in Mealie)")
        check_notify_url(new)
        if only_check:
            files.texts(new.values())
        else:
            files.write(data_dir, new.values())
            note_settings(old, new)  # in the lock: the service must not take it for a change by hand
        return new


def note_settings(old: Config, new: Config, *, by_hand: bool = False) -> None:
    """Put what changed in the history: what only admins may see apart from the rest."""
    mark = _files_mark(new.data_dir)
    for need in (SETTINGS, ADMIN):
        lines = [in_words(o, old.value(o.key), new.value(o.key)) for o in OPTIONS
                 if (o.group in ADMIN_GROUPS or o.key in ADMIN_KEYS) == (need == ADMIN)
                 and old.value(o.key) != new.value(o.key)]
        note_change(new.data_dir, SETTINGS_CHANGED, lines, need=need, files=mark, **({"byHand": True} if by_hand else {}))


def note_settings_by_hand(old: Config, new: Config) -> None:
    """The service found other settings in the files. If nothing on record made them, someone used an editor."""
    last = ActivityLog(new.data_dir).recent(limit=1, kind=SETTINGS_CHANGED)
    if not last or last[0].get("files") != _files_mark(new.data_dir):
        note_settings(old, new, by_hand=True)


def _files_mark(data_dir: Path) -> str:
    return hashlib.sha256(repr(files.version(data_dir)).encode()).hexdigest()[:16]


def in_words(o: Option, old: Any, new: Any) -> str:
    """One changed option as the web page calls it. A secret only as "changed"."""
    if o.secret:
        return f"{o.label}: {'changed' if old and new else 'added' if new else 'removed'}"
    a, b = ({"true": "on", "false": "off"}.get(t, t) if o.kind == "bool" else shown(o.key, t) or "empty" for t in (as_text(old), as_text(new)))
    return f"{o.label}: {a} → {b}"


def check_notify_url(config: Config):
    """The notifier for NOTIFY_URL (None: no URL). Raises ConfigError if it cannot work."""
    from .notify import make_notifiers

    try:
        return make_notifiers(config.notify_url)
    except ValueError as exc:
        raise ConfigError([f"NOTIFY_URL: {exc}"]) from None


def describe_changes(old: Config, new: Config) -> list[str]:
    """What differs, for the log. Secrets only as "changed"."""
    out = []
    for o in OPTIONS:
        a, b = old.value(o.key), new.value(o.key)
        if a != b:
            out.append(f"{o.key} changed (hidden)" if o.secret
                       else f"{o.key}: {as_text(a) or '(empty)'} -> {as_text(b) or '(empty)'}")
    return out
