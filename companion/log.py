"""Logging that never prints secrets.

A filter on the root handler replaces every registered secret, and anything that looks
like an Authorization header, with ``***``. It runs on the final formatted text, so
secrets inside arguments, exceptions and tracebacks are covered too.
Times use the container's local time (set ``TZ``).
"""

from __future__ import annotations

import logging
import re
import sys

LOGGER_NAME = "companion"
_MASK = "***"
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_ACCESS_KEY = re.compile(r"mck_[A-Za-z0-9_-]+")  # our own access keys, wherever they turn up


class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt: str, datefmt: str):
        super().__init__(fmt, datefmt)
        self._secrets: list[str] = []

    def add_secrets(self, secrets: list[str]) -> None:
        # Longest first, so a secret that contains another is masked whole.
        merged = set(self._secrets) | {s for s in secrets if s and len(s) >= 4}
        self._secrets = sorted(merged, key=len, reverse=True)

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self._secrets:
            text = text.replace(secret, _MASK)
        return _ACCESS_KEY.sub(_MASK, _BEARER.sub(r"\1" + _MASK, text))


_formatter = RedactingFormatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")


def setup_logging(level: str = "INFO", secrets: list[str] | None = None, stream=None) -> logging.Logger:
    """Configure the ``companion`` logger. Safe to call more than once."""
    _formatter.add_secrets(secrets or [])
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(_formatter)
    logger.addHandler(handler)
    return logger


def route_library_logger(name: str, level: str = "WARNING") -> None:
    """Send a library's log through our masking handler instead of Python's default one."""
    ours = logging.getLogger(LOGGER_NAME)
    lib = logging.getLogger(name)
    lib.setLevel(level)
    lib.propagate = False
    for handler in list(lib.handlers):
        lib.removeHandler(handler)
    for handler in ours.handlers:
        lib.addHandler(handler)
    if not ours.handlers:
        lib.addHandler(logging.NullHandler())


def add_secrets(secrets: list[str]) -> None:
    _formatter.add_secrets(secrets)


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)
