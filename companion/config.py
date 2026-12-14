"""Settings, read from environment variables.

Every problem is collected and reported together, so a user fixing their compose file
sees all mistakes at once. Secret values (the token, the notify URL) never appear in
error messages, ``repr`` or the startup summary.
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

    def secrets(self) -> list[str]:
        """Values that must never be logged."""
        return [s for s in (self.token, self.notify_url) if s]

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

    def as_int(name: str, default: int, minimum: int) -> int:
        raw = get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError:
            problems.append(f"{name} must be a whole number of seconds, got {raw!r}")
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

    # Mealie URL
    url = get("MEALIE_URL")
    if url is None:
        problems.append("MEALIE_URL is required (for example http://192.168.1.10:9925)")
        url = ""
    else:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            problems.append(f"MEALIE_URL must start with http:// or https:// and name a host, got {url!r}")
        elif parts.query or parts.fragment:
            problems.append("MEALIE_URL must not contain ? or #")
        url = url.rstrip("/")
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
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            problems.append(f"MEALIE_TOKEN_FILE {token_file} does not exist")
        except PermissionError:
            problems.append(f"MEALIE_TOKEN_FILE {token_file} cannot be read (check owner and permissions)")
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"MEALIE_TOKEN_FILE {token_file} cannot be read ({type(exc).__name__})")
        else:
            if not token:
                problems.append(f"MEALIE_TOKEN_FILE {token_file} is empty")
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
    )
    if problems:
        raise ConfigError(problems)
    return config
