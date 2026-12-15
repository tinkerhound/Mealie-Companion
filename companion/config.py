"""Settings, read from environment variables.

Every problem is collected and reported together, so a user fixing their compose file
sees all mistakes at once. Secret values (the token, the notify URL, the AI key) never
appear in error messages, ``repr`` or the startup summary.

AI on / AI off: the AI is on when ``AI_BASE_URL`` and ``AI_MODEL`` are both set, and off
when neither is. Without AI, everything except the AI-only features (clean-up, later AI
tags and AI food matching) works the same.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

from .lines import RANGE_MODES

PARSERS = ("nlp", "brute", "openai")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
AI_UNAVAILABLE_MODES = ("wait-then-continue", "wait", "continue")
NOTIFY_LEVELS = ("problems", "warnings", "review", "activity")  # each includes the ones before
# Per-event switches (auto = follows NOTIFY_LEVEL) and the level each event belongs to.
NOTIFY_EVENTS = {
    "version": "warnings",  # untested Mealie version
    "skipped": "warnings",  # recipe skipped after repeated failures
    "ai": "warnings",  # recipes wait for the AI / AI is back
    "review": "review",  # recipe tagged for review
    "suggestion": "review",  # clean-up suggestion waiting for approval
    "tags": "review",  # new tag names or unused tags waiting for approval; unused tags deleted
    "processed": "activity",  # recipe parsed
    "foods": "activity",  # new foods created
}
NOTIFY_SWITCHES = ("auto", "on", "off")
# TAG_CLEANUP: off | recipes (fix tags on each recipe, never delete from Mealie) |
# approve (same, plus empty tags wait for the owner's OK to delete) | auto (deletes them itself)
TAG_CLEANUP_MODES = ("off", "recipes", "approve", "auto")
NOTIFY_GROUPINGS = ("per-check", "per-recipe")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(Exception):
    """One or more settings are missing or invalid."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Invalid settings:\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class Config:
    mealie_url: str
    token: str = field(repr=False)
    token_source: str = "MEALIE_TOKEN"
    poll_seconds: int = 120
    settle_seconds: int = 60
    stale_seconds: int = 1800
    parser: str = "nlp"
    min_confidence: float = 0.85
    create_foods: bool = False
    ranges: str = "text"
    review_tag: str = "Needs review"
    backfill: bool = False
    dry_run: bool = False
    notify_url: str = field(default="", repr=False)
    data_dir: Path = Path("/data")
    log_level: str = "INFO"
    cleanup: bool = False
    ai_base_url: str = ""
    ai_model: str = ""
    ai_api_key: str = field(default="", repr=False)
    ai_key_source: str = ""
    ai_timeout_seconds: int = 180
    ai_tag: str = "AI enhanced"
    ai_unavailable: str = "wait-then-continue"
    ai_wait_hours: int = 6
    ai_catch_up: bool = True
    ai_during_dry_run: bool = True
    ai_tags: bool = False
    tag_cleanup: str = "approve"
    notify_level: str = "warnings"
    notify_switches: dict = field(default_factory=lambda: {e: "auto" for e in NOTIFY_EVENTS})
    notify_grouping: str = "per-check"
    notify_summary: bool = False
    notify_summary_time: str = "08:00"

    @property
    def ai_on(self) -> bool:
        """True when an AI endpoint is set up (AI_BASE_URL and AI_MODEL)."""
        return bool(self.ai_base_url and self.ai_model)

    def secrets(self) -> list[str]:
        """Values that must never be logged."""
        return [s for s in (self.token, self.notify_url, self.ai_api_key) if s]

    def summary(self) -> dict[str, str]:
        """Safe description for the startup log and the `config` command."""
        notify = "off"
        if self.notify_url:
            scheme = urlsplit(self.notify_url).scheme or "?"
            notify = f"{scheme}://*** (hidden)"
        return {
            "MEALIE_URL": self.mealie_url,
            "token": f"set, from {self.token_source}",
            "POLL_SECONDS": str(self.poll_seconds),
            "SETTLE_SECONDS": str(self.settle_seconds),
            "STALE_SECONDS": str(self.stale_seconds),
            "PARSER": self.parser,
            "MIN_CONFIDENCE": str(self.min_confidence),
            "CREATE_FOODS": str(self.create_foods).lower(),
            "RANGES": self.ranges,
            "REVIEW_TAG": self.review_tag or "(off)",
            "BACKFILL": str(self.backfill).lower(),
            "DRY_RUN": str(self.dry_run).lower(),
            "NOTIFY_URL": notify,
            "DATA_DIR": str(self.data_dir),
            "LOG_LEVEL": self.log_level,
            "AI": f"on ({self.ai_model} at {self.ai_base_url})" if self.ai_on else "off",
            "AI_API_KEY": f"set, from {self.ai_key_source}" if self.ai_api_key else "(none)",
            "AI_TIMEOUT_SECONDS": str(self.ai_timeout_seconds),
            "CLEANUP": str(self.cleanup).lower(),
            "AI_TAG": self.ai_tag or "(off)",
            "AI_UNAVAILABLE": self.ai_unavailable,
            "AI_WAIT_HOURS": str(self.ai_wait_hours),
            "AI_CATCH_UP": str(self.ai_catch_up).lower(),
            "AI_DURING_DRY_RUN": str(self.ai_during_dry_run).lower(),
            "AI_TAGS": str(self.ai_tags).lower(),
            "TAG_CLEANUP": self.tag_cleanup,
            "NOTIFY_LEVEL": self.notify_level,
            **{f"NOTIFY_{e.upper()}": self.notify_switches.get(e, "auto") for e in NOTIFY_EVENTS},
            "NOTIFY_GROUPING": self.notify_grouping,
            "NOTIFY_SUMMARY": (f"on at {self.notify_summary_time}" if self.notify_summary else "off"),
        }


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build a Config from ``env`` (default: the process environment)."""
    env = os.environ if env is None else env
    problems: list[str] = []

    def get(name: str) -> str | None:
        value = env.get(name)
        if value is None:
            return None
        value = value.strip()
        return value or None

    def as_int(name: str, default: int, minimum: int, unit: str = "seconds") -> int:
        raw = get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError:
            problems.append(f"{name} must be a whole number of {unit}, got {raw!r}")
            return default
        if value < minimum:
            problems.append(f"{name} must be at least {minimum}, got {value}")
        return value

    def as_bool(name: str, default: bool) -> bool:
        raw = get(name)
        if raw is None:
            return default
        low = raw.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        problems.append(f"{name} must be true or false, got {raw!r}")
        return default

    def read_secret_file(name: str, path: str) -> str:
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

    def check_base_url(name: str, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            problems.append(f"{name} must start with http:// or https:// and name a host, got {value!r}")
        elif parts.query or parts.fragment:
            problems.append(f"{name} must not contain ? or #")
        return value.rstrip("/")

    # Mealie URL
    url = get("MEALIE_URL")
    if url is None:
        problems.append("MEALIE_URL is required (for example http://192.168.1.10:9925)")
        url = ""
    else:
        url = check_base_url("MEALIE_URL", url)
        if url.endswith("/api"):
            problems.append("MEALIE_URL is the base address, without /api at the end")

    # Token: exactly one of MEALIE_TOKEN and MEALIE_TOKEN_FILE
    token = ""
    token_source = "MEALIE_TOKEN"
    direct = get("MEALIE_TOKEN")
    token_file = get("MEALIE_TOKEN_FILE")
    if direct and token_file:
        problems.append("Set MEALIE_TOKEN or MEALIE_TOKEN_FILE, not both")
    elif token_file:
        token_source = f"MEALIE_TOKEN_FILE ({token_file})"
        token = read_secret_file("MEALIE_TOKEN_FILE", token_file)
    elif direct:
        token = direct
    else:
        problems.append("MEALIE_TOKEN or MEALIE_TOKEN_FILE is required (create an API token in Mealie)")
    if token and any(c.isspace() for c in token):
        problems.append(f"The token from {token_source} contains spaces or line breaks; it should be one line")

    poll = as_int("POLL_SECONDS", 120, 10)
    settle = as_int("SETTLE_SECONDS", 60, 0)
    stale = as_int("STALE_SECONDS", 1800, 60)
    if stale <= poll:
        problems.append(f"STALE_SECONDS ({stale}) must be longer than POLL_SECONDS ({poll})")

    parser = (get("PARSER") or "nlp").lower()
    if parser not in PARSERS:
        problems.append(f"PARSER must be one of {', '.join(PARSERS)}, got {parser!r}")

    min_conf = 0.85
    raw_conf = get("MIN_CONFIDENCE")
    if raw_conf is not None:
        try:
            min_conf = float(raw_conf)
        except ValueError:
            problems.append(f"MIN_CONFIDENCE must be a number between 0 and 1, got {raw_conf!r}")
        else:
            if not 0 < min_conf <= 1:
                problems.append(f"MIN_CONFIDENCE must be above 0 and at most 1, got {min_conf}")

    ranges = (get("RANGES") or "text").lower()
    if ranges not in RANGE_MODES:
        problems.append(f"RANGES must be one of {', '.join(RANGE_MODES)}, got {ranges!r}")
        ranges = "text"

    # REVIEW_TAG: unset means the default; set to empty means off.
    review_tag = env.get("REVIEW_TAG")
    review_tag = "Needs review" if review_tag is None else review_tag.strip()

    log_level = (get("LOG_LEVEL") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        problems.append(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, got {log_level!r}")

    notify_url = get("NOTIFY_URL") or ""
    if notify_url and "://" not in notify_url:
        problems.append("NOTIFY_URL must start with a scheme such as ntfys://, https:// or discord://")

    data_dir = Path(get("DATA_DIR") or "/data")

    def choice(name: str, options: tuple, default: str) -> str:
        value = (get(name) or default).lower()
        if value not in options:
            problems.append(f"{name} must be one of {', '.join(options)}, got {value!r}")
            return default
        return value

    notify_level = choice("NOTIFY_LEVEL", NOTIFY_LEVELS, "warnings")
    notify_switches = {e: choice(f"NOTIFY_{e.upper()}", NOTIFY_SWITCHES, "auto") for e in NOTIFY_EVENTS}
    notify_grouping = choice("NOTIFY_GROUPING", NOTIFY_GROUPINGS, "per-check")
    summary_time = get("NOTIFY_SUMMARY_TIME") or "08:00"
    try:
        hh, mm = summary_time.split(":")
        if not (len(mm) == 2 and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
            raise ValueError
        summary_time = f"{int(hh):02d}:{mm}"
    except ValueError:
        problems.append(f"NOTIFY_SUMMARY_TIME must be a time like 08:00 (24-hour), got {summary_time!r}")
        summary_time = "08:00"

    # AI (optional). Both AI_BASE_URL and AI_MODEL, or neither.
    ai_url = get("AI_BASE_URL") or ""
    ai_model = get("AI_MODEL") or ""
    if ai_url:
        ai_url = check_base_url("AI_BASE_URL", ai_url)
        if ai_url.endswith("/chat/completions"):
            problems.append("AI_BASE_URL is the base address (for example http://host:11434/v1), "
                            "without /chat/completions")
    if ai_url and not ai_model:
        problems.append("AI_MODEL is required when AI_BASE_URL is set (for example qwen3:8b)")
    if ai_model and not ai_url:
        problems.append("AI_BASE_URL is required when AI_MODEL is set (for example http://192.168.1.20:11434/v1)")
    ai_key = ""
    ai_key_source = ""
    key_direct = get("AI_API_KEY")
    key_file = get("AI_API_KEY_FILE")
    if key_direct and key_file:
        problems.append("Set AI_API_KEY or AI_API_KEY_FILE, not both")
    elif key_file:
        ai_key_source = f"AI_API_KEY_FILE ({key_file})"
        ai_key = read_secret_file("AI_API_KEY_FILE", key_file)
    elif key_direct:
        ai_key, ai_key_source = key_direct, "AI_API_KEY"
    if ai_key and any(c.isspace() for c in ai_key):
        problems.append(f"The AI key from {ai_key_source} contains spaces or line breaks; it should be one line")
    if ai_key and not ai_url:
        problems.append("AI_API_KEY is set but AI_BASE_URL is not; set up the AI or remove the key")
    ai_timeout = as_int("AI_TIMEOUT_SECONDS", 180, 10)
    # AI_TAG: unset means the default; set to empty means off (like REVIEW_TAG).
    ai_tag = env.get("AI_TAG")
    ai_tag = "AI enhanced" if ai_tag is None else ai_tag.strip()
    ai_unavailable = (get("AI_UNAVAILABLE") or "wait-then-continue").lower()
    if ai_unavailable not in AI_UNAVAILABLE_MODES:
        problems.append(f"AI_UNAVAILABLE must be one of {', '.join(AI_UNAVAILABLE_MODES)}, got {ai_unavailable!r}")
        ai_unavailable = "wait-then-continue"
    ai_wait_hours = as_int("AI_WAIT_HOURS", 6, 1, unit="hours")
    cleanup = as_bool("CLEANUP", False)
    ai_tags = as_bool("AI_TAGS", False)
    if ai_tags and not (ai_url and ai_model):
        problems.append("AI_TAGS=true needs the AI: set AI_BASE_URL and AI_MODEL, or set AI_TAGS=false")
    tag_cleanup = (get("TAG_CLEANUP") or "approve").lower()
    if tag_cleanup not in TAG_CLEANUP_MODES:
        problems.append(f"TAG_CLEANUP must be one of {', '.join(TAG_CLEANUP_MODES)}, got {tag_cleanup!r}")
        tag_cleanup = "approve"
    if cleanup and not (ai_url and ai_model):
        problems.append("CLEANUP=true needs the AI: set AI_BASE_URL and AI_MODEL, or set CLEANUP=false")

    config = Config(
        mealie_url=url,
        token=token,
        token_source=token_source,
        poll_seconds=poll,
        settle_seconds=settle,
        stale_seconds=stale,
        parser=parser,
        min_confidence=min_conf,
        create_foods=as_bool("CREATE_FOODS", False),
        ranges=ranges,
        review_tag=review_tag,
        backfill=as_bool("BACKFILL", False),
        dry_run=as_bool("DRY_RUN", False),
        notify_url=notify_url,
        data_dir=data_dir,
        log_level=log_level,
        cleanup=cleanup,
        ai_base_url=ai_url,
        ai_model=ai_model,
        ai_api_key=ai_key,
        ai_key_source=ai_key_source,
        ai_timeout_seconds=ai_timeout,
        ai_tag=ai_tag,
        ai_unavailable=ai_unavailable,
        ai_wait_hours=ai_wait_hours,
        ai_catch_up=as_bool("AI_CATCH_UP", True),
        ai_during_dry_run=as_bool("AI_DURING_DRY_RUN", True),
        ai_tags=ai_tags,
        tag_cleanup=tag_cleanup,
        notify_level=notify_level,
        notify_switches=notify_switches,
        notify_grouping=notify_grouping,
        notify_summary=as_bool("NOTIFY_SUMMARY", False),
        notify_summary_time=summary_time,
    )
    if problems:
        raise ConfigError(problems)
    return config
