"""Settings, AI: how the model is asked, and the models the AI server offers, looked up after a press on the button."""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from ..ai import AiClient, AiUnavailable, is_ollama, way_of
from ..ai_helper import AiHelper
from ..config import Config, save_changes
from ..options import ConfigError
from ..state import iso
from ..store import Busy
from .settings_page import in_words

NOT_YET = "not-chosen-yet"  # the address can't be checked without a model; what is typed there is no reason to give no list
MOST = 1000
_LOOKING = threading.Lock()  # one list at a time: a slow server never keeps more than one of the web page's threads


def notes(config: Config, helper: AiHelper | None = None, at: Callable[[str], str] = str) -> dict[str, tuple[str, bool]]:
    """Under the model: how it is asked for its answers, once that is known. Under AI_CONTEXT: whether it is used.
    Under AI_HELPER_URL: that the helper can't be reached."""
    way = way_of(config.ai_base_url, config.ai_model) if config.ai_on else ""
    out = {"AI_MODEL": (f"“{config.ai_model}” is asked for answers {way}.", False)} if way else {}
    if config.ai_on and config.ai_context:
        found = is_ollama(config.ai_base_url)
        out["AI_CONTEXT"] = (("This is an Ollama server, so this is used.", False) if found else
                             ("Companion looks at its next question whether this is an Ollama server. For another one this is not used.", False) if found is None else
                             ("This AI address is not an Ollama server that ends in /v1, so this is not used. Set it in that server itself.", True))
    if config.ai_helper_url and helper and (trouble := helper.trouble):
        out["AI_HELPER_URL"] = (f"The last call to your helper did not arrive: {trouble[0]} ({at(iso(trouble[1]))}).", True)
    return out


def test_helper(config: Config, changes: Mapping[str, str], helper: AiHelper) -> dict[str, Any]:
    """After "Send a test": what to show under the button. Only for what is saved."""
    if not config.ai_helper_url or {"AI_HELPER_URL", "AI_HELPER_KEY"} & set(changes):
        return {"text": "Save the address and key first, then send a test.", "bad": True}
    why = helper.test(config)
    return {"text": f"It did not arrive: {why}." if why else "Your helper heard it.", "bad": bool(why)}


def models(config: Config, typed: Mapping[str, str], key: Mapping[str, str], make_ai: Callable[[Config], AiClient | None]) -> dict[str, Any]:
    """What to show under the model: ``names``, and ``text`` that says how it went (``bad``: not well).

    ``typed`` is the form, ``key`` a new AI key in it ("" = to be removed). Nothing is saved, but it goes through the same
    checks as saving does: the saved key is never sent to an address it was not entered for.
    """
    def bad(text: str) -> dict[str, Any]:
        return {"names": [], "text": text, "bad": True}

    address = typed.get("AI_BASE_URL", "")
    if not address:
        return bad("Fill in the AI address first.")
    try:
        new = save_changes(config.data_dir, {"AI_BASE_URL": address, "AI_MODEL": NOT_YET, **key}, only_check=True)
    except ConfigError as exc:
        return bad(in_words("; ".join(exc.problems)) + ".")
    except Busy:
        return bad("Companion was busy. Try again in a minute.")
    if not _LOOKING.acquire(timeout=2):
        return bad("Companion is still waiting for another list of models. Try again in a few seconds.")
    try:
        names = make_ai(new).models()
    except AiUnavailable as exc:
        if exc.status in (404, 405, 501):
            return bad(f"This address gives no list of models (HTTP {exc.status}). Check that it is right (it mostly ends in /v1), or type "
                       "the model's name yourself.")
        return bad(exc.for_people.removesuffix(" Nothing was changed."))
    finally:
        _LOOKING.release()
    if names is None:
        return bad("This address answers, but not with a list of models. Check that it is right (it mostly ends in /v1), or type the "
                   "model's name yourself.")
    if not names:
        return bad("The AI server answers, but has no models yet. Add one there first.")
    many = f"{len(names)} models" if len(names) != 1 else "1 model"
    return {"names": sorted(names, key=str.casefold)[:MOST], "bad": False, "retype": bool(key.get("AI_API_KEY")),
            "text": f"{many} found{f', the first {MOST} are shown' if len(names) > MOST else ''}. Choose one, or type the name above. "
                    "Then press Save."}
