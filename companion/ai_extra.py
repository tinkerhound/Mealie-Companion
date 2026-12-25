"""AI_EXTRA: settings of the owner's own that go along with every question to the AI, as one JSON object.

For what only some services know, such as ``{"reasoning_effort": "none"}``. What Companion sets itself can't be in it:
the model, the text, the form of the answer, how long it may be, and how it is sent. The value is an ordinary setting,
shown on the page and in the history, so what looks like a key or password is refused.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

MAX_CHARS = 2000
MAX_DEPTH = 20
# As ``bare`` makes them: "Model", "max-tokens" and "maxTokens" are the same setting to some servers.
TAKEN = {
    "model", "models", "route", "preset", "fallbacks", "apibase", "baseurl", "extraheaders", "extraquery",  # which AI, and where
    "messages", "prompt", "input", "instructions", "system",  # the question
    "responseformat", "format", "jsonschema", "responseschema", "responsemimetype", "grammar", "structuredoutputs", "guidedjson",
    "guidedregex", "guidedchoice", "guidedgrammar", "tools", "toolchoice", "functions", "functioncall", "n",  # the form of the answer
    "maxtokens", "maxcompletiontokens", "maxoutputtokens", "maxnewtokens", "numpredict", "npredict", "stream", "streamoptions",  # its length, and how it is sent
}
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.:-]+")
_SECRET_NAME = re.compile(r"^key$|(?:apikey|accesskey|secretkey|privatekey|token|password|passwd|secret|authorization|credentials?|cookie)$")
_SECRET_VALUE = re.compile(r"\s*(?:bearer\s|sk[-_])", re.I)


def bare(name: str) -> str:
    """The name without capitals, spaces and signs."""
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", name).casefold())


def clean(text: str, name: str = "AI_EXTRA") -> str:
    """The object as one line of JSON, "" for an empty one. Raises ValueError; the message never has the value in it."""
    if len(text) > MAX_CHARS:
        raise ValueError(f"{name} can be at most {MAX_CHARS} characters")
    try:
        found = json.loads(text, object_pairs_hook=_once, parse_constant=_no_constant)
        _not_too_deep(found)
        out = json.dumps(found, allow_nan=False)
    except _Twice:
        raise ValueError(f"{name} has the same name in it twice") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f'{name} is not valid JSON (look near character {exc.pos + 1}). Example: {{"reasoning_effort": "none"}}') from None
    except (ValueError, RecursionError):
        raise ValueError(f"{name} has a number or a part in it that can't be sent") from None
    if not isinstance(found, dict):
        raise ValueError(f'{name} must be one JSON object, between {{ and }}. Example: {{"reasoning_effort": "none"}}')
    names = _names(found)
    taken = {key for key in names if bare(key) in TAKEN}
    if taken:
        raise ValueError(f"{name} can't have {', '.join(sorted(taken))} in it: Companion sets that itself")
    if _has_secret(found):
        raise ValueError(f"{name} must not hold a key, token or password: it is shown on the page. Use AI_API_KEY for the key")
    if not all(map(_PLAIN_NAME.fullmatch, names)):
        raise ValueError(f"{name} has a name in it with something else than plain letters, digits and _ - . :")
    return out if found else ""


class _Twice(ValueError):
    pass


def _once(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _Twice()
    return out


def _no_constant(_: str) -> None:
    raise ValueError()


def _not_too_deep(value: Any, left: int = MAX_DEPTH) -> None:
    if not left:
        raise ValueError()
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        _not_too_deep(item, left - 1)


def _names(found: dict) -> list[str]:
    """The names of the settings; also those in "extra_body", which some services unpack into the request."""
    out = list(found)
    for key, value in found.items():
        if bare(key) == "extrabody" and isinstance(value, dict):
            out += _names(value)
    return out


def _has_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_SECRET_NAME.search(bare(key)) or _has_secret(item) for key, item in value.items())
    if isinstance(value, list):
        return any(map(_has_secret, value))
    return isinstance(value, str) and bool(_SECRET_VALUE.match(value))
