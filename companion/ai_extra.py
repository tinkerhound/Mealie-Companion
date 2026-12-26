"""AI_EXTRA: settings of the owner's own that go along with every question to the AI, as one JSON object.

For what only some services know, such as ``{"reasoning_effort": "none"}``. What Companion sets itself can't be in it:
the model, the text, the form of the answer, how long it may be, and how it is sent. The value is an ordinary setting,
shown on the page and in the history, so what looks like a key or password is refused.
"""

from __future__ import annotations

import base64
import json
import re
import unicodedata
from typing import Any

from .log import hide

MAX_CHARS = 2000
MAX_DEPTH = 20
# As ``bare`` makes them: "Model", "max-tokens" and "maxTokens" are the same setting to some servers.
TAKEN = {
    "model", "models", "route", "preset", "fallbacks", "apibase", "baseurl", "extraheaders", "extraquery",  # which AI, and where
    "messages", "prompt", "input", "instructions", "system", "systeminstruction", "systemprompt", "chattemplate",  # the question
    "responseformat", "format", "jsonschema", "responseschema", "responsemimetype", "grammar", "structuredoutputs", "guidedjson",
    "guidedregex", "guidedchoice", "guidedgrammar", "tools", "toolchoice", "functions", "functioncall", "n",  # the form of the answer
    "stream", "streamoptions",  # how it is sent
}
LENGTH = {"maxtokens", "maxcompletiontokens", "maxoutputtokens", "maxnewtokens", "numpredict", "npredict"}
TAKEN |= LENGTH
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.:-]+")
_SECRET_NAME = re.compile(r"^key$|(?:apikey|accesskey|secretkey|privatekey|token|password|passwd|secret|authorization|credentials?|cookie|bearer|auth)$")
_A_WORD = re.compile(r"(?:add|force)?(?:bos|eos|eot|eom|pad|unk|sep|cls|mask|stop)token")  # of the model: "eos_token" is no key
# "sk_SK" is a language. In an address, what stands before the @ is a name and password.
_SECRET_VALUE = re.compile(r"\bbearer\s|\bg?sk[-_](?!sk(?![\w-]))|\b(?-i:AIza)|://[^/?#\s]*@", re.I)
_BASIC = re.compile(r"\bbasic\s+([a-z0-9+/]+)", re.I)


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
    if len(out) > MAX_CHARS:  # this is what is saved, and read again by this same check
        raise ValueError(f"{name} can be at most {MAX_CHARS} characters the way it is saved, and this is {len(out)} (a letter like é counts for 6)")
    return out if found else ""


def holds(text: str, secret: str) -> bool:
    """Whether this value has the secret in it, however it is written there."""
    return hide(text, [secret]) != text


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
    """The names of the settings; also those in "extra_body", which some services unpack into the request, and a
    length in "options", where Ollama has it."""
    out = list(found)
    for key, value in found.items():
        if bare(key) == "extrabody" and isinstance(value, dict):
            out += _names(value)
        if bare(key) == "options" and isinstance(value, dict):
            out += [inner for inner in value if bare(inner) in LENGTH]
    return out


def _has_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_secret_name(bare(key)) or _has_secret(key) or _has_secret(item) for key, item in value.items())
    if isinstance(value, list):
        return any(map(_has_secret, value))
    return isinstance(value, str) and bool(_SECRET_VALUE.search(value) or any(map(_name_and_password, _BASIC.findall(value))))


def _secret_name(name: str) -> bool:
    return bool(_SECRET_NAME.search(name)) and not _A_WORD.fullmatch(name)


def _name_and_password(text: str) -> bool:
    """What stands behind "Basic" in a sign-in: name:password in base64."""
    try:
        return ":" in base64.b64decode(text + "=" * (-len(text) % 4)).decode()
    except ValueError:
        return False
