"""Logging that never prints secrets.

A filter on the root handler replaces every registered secret, and anything that looks
like an Authorization header, with ``***``. It runs on the final formatted text, so
secrets inside arguments, exceptions and tracebacks are covered too, also when JSON, a web
address or a web page writes them in another way (``hide``).
Times use the container's local time (set ``TZ``).

A recipe's name can have a line break in it. So one message is always one line, and the lines of a traceback start
with spaces: nobody can write a line that looks like ours (fail2ban acts on "Failed sign-in from ...").
"""

from __future__ import annotations

import functools
import itertools
import logging
import re
import sys
from typing import Iterable

LOGGER_NAME = "companion"
_MASK = "***"
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_ACCESS_KEY = re.compile(r"mck_[A-Za-z0-9_-]+")  # our own access keys, wherever they turn up
_BREAKS = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ud800-\udfff]")  # also what a terminal would act on


def _any_way(char: str, n: int) -> str:
    """Finds this character n times: as it is, and as JSON (also JSON in JSON), a web address or a web page writes it."""
    json_way = "".join(rf"\\{{0,8}}u(?i:{char.encode('utf-16-be', 'surrogatepass')[i:i + 2].hex()})"
                       for i in range(0, len(char.encode("utf-16-be", "surrogatepass")), 2))
    raw = char.encode("utf-8", "surrogatepass")
    ways = [json_way, "".join(f"%(?:25){{0,3}}(?i:{b:02x})" for b in raw), f"&#0*{ord(char)};", f"&#[xX]0*(?i:{ord(char):x});"]
    ways += {"&": ["&amp;"], "<": ["&lt;"], ">": ["&gt;"], '"': ["&quot;"], "'": ["&apos;"]}.get(char, [])
    if len(raw) > 1:  # sent as Latin-1, and read as something else
        ways += ["\ufffd", re.escape(raw.decode("latin-1")), *([f"%(?i:{ord(char):02x})"] if ord(char) < 256 else [])]
    if char == "\\":  # in JSON each one is two, so a row of them is one thing (and takes the one of a "\\u...." behind it)
        return rf"(?:(?:{'|'.join(ways)}){{{n}}}|\\{{{n},{16 * n}}}+)"
    return rf"(?:{'|'.join(ways)}|\\{{0,8}}{re.escape(char)})" * n


@functools.cache
def _finder(secret: str) -> re.Pattern[str]:
    return re.compile("".join(_any_way(char, len(list(same))) for char, same in itertools.groupby(secret)) + "|" + re.escape(secret))


def hide(text: str, secrets: Iterable[str]) -> str:
    """The text with *** for each secret. Do this before a text is cut: a part of a secret is not found any more."""
    for secret in sorted((s for s in secrets if len(s) >= 4), key=len, reverse=True):  # one that contains another as a whole
        text = _finder(secret).sub(_MASK, text)
    return text


def one_line(text: str) -> str:
    return _CONTROL.sub(lambda m: f"\\x{ord(m[0]):02x}", _BREAKS.sub(" / ", text))


def _messages(exc: BaseException | None, seen: set[int]) -> list[str]:
    """What this exception and all that come with it in a traceback say."""
    if exc is None or id(exc) in seen:
        return []
    seen.add(id(exc))
    out = [str(exc), *(str(n) for n in getattr(exc, "__notes__", None) or ())]
    for other in (exc.__cause__, exc.__context__, *(getattr(exc, "exceptions", None) or ())):
        out += _messages(other, seen)
    return out


class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt: str, datefmt: str):
        super().__init__(fmt, datefmt)
        self._secrets: list[str] = []

    def add_secrets(self, secrets: list[str]) -> None:
        self._secrets = sorted(set(self._secrets) | {s for s in secrets if s})

    def formatMessage(self, record: logging.LogRecord) -> str:
        return one_line(self._mask(super().formatMessage(record)))  # masked first: a secret can have a line break too

    def formatException(self, ei) -> str:
        text = super().formatException(ei)
        try:
            said = _messages(ei[1], set())
        except Exception:  # an exception that can't say what it is
            said = []
        for message in sorted((m for m in said if len(m.splitlines()) > 1), key=len, reverse=True):
            text = text.replace(message, one_line(self._mask(message)))
        return "\n".join(f"  {one_line(line)}" for line in self._mask(text).splitlines())

    def format(self, record: logging.LogRecord) -> str:
        return self._mask(super().format(record))

    def _mask(self, text: str) -> str:
        return _ACCESS_KEY.sub(_MASK, _BEARER.sub(r"\1" + _MASK, hide(text, self._secrets)))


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
