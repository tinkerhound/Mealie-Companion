"""What the Version page shows. Only what ``release.py`` knows already: opening the page asks nobody anything."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from ..release import Build, Found, parse_notes, pieces

IMAGES = {"dev": "the beta (:dev)", "main": "the stable one (:latest)"}


def _parts(parts) -> list[dict[str, Any]]:
    return [{"heading": heading, "lines": [pieces(line) for line in lines]} for heading, lines in parts]


def view(build: Build, found: Found, notes: str, *, on: bool, at: Callable[[datetime], str]) -> dict[str, Any]:
    if not build.known:
        word, tone = "Can't tell", ""
        text = "This image has no note about its build, for example because it was built by hand. So Companion can't look for a newer one."
    elif not on:
        word, tone, text = "Not checked", "", "Looking for a newer version is off."
    elif found.newer:
        word, tone = "Newer one available", ""
        text = "Update the container when it suits you, the way you always do."
    elif found.newer is False:
        word, tone, text = "Latest", "ok", "You have the latest version for this image."
    elif found.failed:
        word, tone, text = "Not known yet", "", "GitHub gave no answer. Companion tries again by itself."
    else:
        word, tone, text = "Not checked yet", "", "Companion looks soon after it starts."
    versions = [{"name": name, "parts": _parts(parts)} for name, parts in parse_notes(notes) if parts]
    return {
        "version": build.version, "image": "" if build.tagged else IMAGES.get(build.ref, build.ref), "build": build.short,
        "link": f"https://github.com/{build.repo}/commit/{build.commit}" if build.repo and build.commit else "",
        "date": at(build.date) if build.date else "",
        "word": word, "tone": tone, "text": text, "can_ask": build.known and on, "on": on,
        "answered": at(found.answered) if found.answered else "",
        "failed": found.failed and found.answered is not None,  # the answer above is an older one
        "newer": {"version": found.version, "build": found.commit[:7], "date": at(found.date) if found.date else "",
                  "parts": _parts(found.news)} if found.newer else None,
        "versions": versions}
