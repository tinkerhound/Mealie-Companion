"""Mealie's profile pictures and recipe photos, passed on, so the browser doesn't have to reach Mealie.

Mealie gives them to anyone who knows the id, so no token is sent. They are kept in memory for a few
minutes. Without a picture, or while Mealie is away, the page gets an empty one: the first letter of the
name is behind it and shows. That works without any script.
"""

from __future__ import annotations

import re
import threading
import time

from ..httpclient import NOT_FOUND, HttpError, JsonClient, path_part
from ..log import get_logger

log = get_logger("web")
WEBP = "image/webp"
EMPTY = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>', "image/svg+xml")
KEEP, RETRY_AFTER = 300, 60  # seconds; the second when Mealie gave no good answer
TIMEOUT_S = 3
TOTAL_S = 30  # for a whole picture
MAX_BYTES, MAX_TOTAL = 5 * 1024 * 1024, 20 * 1024 * 1024
_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


class Pictures:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()  # one at a time: the others then know at once that Mealie is away
        self._kept: dict[tuple[str, str], tuple[float, bytes | None]] = {}  # (Mealie, path) -> (until, picture)
        self._away: tuple[str, float] = ("", 0.0)  # this Mealie gives no answer; don't ask until then

    def get(self, mealie_url: str, user_id: str) -> tuple[bytes, str]:
        """Of a person: (the picture, its type)."""
        return self._get(mealie_url, f"/api/media/users/{path_part(user_id)}/profile.webp") if _ID.fullmatch(user_id) else EMPTY

    def recipe(self, mealie_url: str, recipe_id: str, image: str) -> tuple[bytes, str]:
        """``image``: what the recipe says about its photo; another photo has another one."""
        return self._get(mealie_url, f"/api/media/recipes/{path_part(recipe_id)}/images/min-original.webp?version={path_part(image)}") if _ID.fullmatch(recipe_id) else EMPTY

    def _get(self, mealie_url: str, path: str) -> tuple[bytes, str]:
        key = (mealie_url, path)
        with self._lock:
            now = self.clock()
            until, picture = self._kept.get(key, (now, None))
            if now >= until and not (self._away[0] == mealie_url and now < self._away[1]):
                until, picture = self._ask(key, picture)
                self._keep(key, until, picture)
        return (picture, WEBP) if picture else EMPTY

    def _ask(self, key: tuple[str, str], old: bytes | None) -> tuple[float, bytes | None]:
        url, path = key
        http = JsonClient(url, {"Accept": WEBP}, timeout=TIMEOUT_S, retries=0)
        try:
            data = http.download(path, limit=MAX_BYTES, total=TOTAL_S)
        except HttpError as exc:
            if exc.kind == NOT_FOUND:
                return self.clock() + KEEP, None
            log.debug("No picture from Mealie (%s)", exc.kind)
            if exc.retryable:
                self._away = (url, self.clock() + RETRY_AFTER)
            return self.clock() + RETRY_AFTER, old
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return self.clock() + KEEP, None
        return self.clock() + KEEP, data

    def _keep(self, key: tuple[str, str], until: float, picture: bytes | None) -> None:
        self._kept.pop(key, None)
        self._kept[key] = (until, picture)  # the newest is last
        while sum(len(p or b"") for _, p in self._kept.values()) > MAX_TOTAL:
            del self._kept[next(iter(self._kept))]
