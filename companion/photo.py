"""The photo of a recipe that has none in Mealie: the one its own web page publishes.

As in ``author.py``, Mealie reads the page of the recipe's source link once more, and Companion takes the address of the picture from
the recipe data (schema.org ``image``) in it. Companion downloads no picture itself: when a person says so, ``writer.add_photo`` has
Mealie fetch it.

``<data>/photos.json`` remembers what was found:

    {id: {"source", "at", "result": "found" | "none" | "failed", "why"?, "url"?: the picture}}
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urljoin, urlsplit

from .author import CUT_OFF, FAILED, FOUND, NO_RECIPE, NONE, NOT_READ, SOURCE_CHARS, TOO_LONG, source_of, web_link
from .cleanup_feature import SuggestionStore
from .httpclient import AUTH, FORBIDDEN, NOT_FOUND, REDIRECT, TIMEOUT, HttpError
from .measure_feature import still_fits
from .mealie import MealieClient
from .state import iso
from .store import SnapshotStore, file_lock, read_checked, utc_now, write_json
from .writer import PHOTO as FEATURE, WriteResult, add_photo

FILE = "photos.json"
_RELATIVE = re.compile(r"\.{0,2}/|[^\s:.]+\.(?:jpe?g|png|webp|gif|avif)(?:\?\S*)?$", re.I)  # "/a.jpg", "../a.jpg", "images/a.jpg"
_SMALLER = re.compile(r"-([1-9]\d{1,4})x([1-9]\d{1,4})(?=\.\w+(?:\?|$))", re.ASCII)  # a smaller copy, by its name
MOST, DEEP = 50, 4  # pictures looked at in one list, and lists in lists


def usable(value: Any) -> str:
    """The address of a picture that Mealie may be sent to, else "". A page can name any address, also one inside someone's home."""
    url = web_link(value, SOURCE_CHARS)
    try:  # as it is looked up: "127.0.0。1" is 127.0.0.1 too
        host = (urlsplit(url).hostname or "").encode("idna").decode().lower().rstrip(".") if url else ""
    except ValueError:
        return ""
    if re.search(r"(?:^|\.)(?:\d+|0x[0-9a-f]*)$", host) or ":" in host:
        try:
            ip = ipaddress.ip_address(host)
            return url if ip.is_global and not ip.is_multicast else ""
        except ValueError:
            return ""
    return "" if host.endswith((".local", ".internal", ".localhost", ".lan", ".home", ".home.arpa")) else url


def site(url: str) -> str:
    """"example.com", to show with a link."""
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _number(value: Any) -> float:
    if isinstance(value, dict):  # a QuantitativeValue
        value = value.get("value")
    if isinstance(value, str):
        found = re.fullmatch(r"\s*(\d{1,6})(?:\.\d{1,6})?\s*(?:px)?\s*", value, re.ASCII)
        return float(found[1]) if found else 0
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1_000_000 else 0


def _pictures(value: Any, source: str, size: float = 0, depth: int = 0) -> Iterator[tuple[float, str]]:
    """(its size, 0 when the page does not say; its address)."""
    if isinstance(value, str):
        text = value.strip().replace("&amp;", "&")
        try:
            url = usable(urljoin(source, text) if _RELATIVE.match(text) else text)
        except ValueError:
            url = ""
        if url:
            yield size, url
    elif isinstance(value, list) and depth < DEEP:
        for one in value[:MOST]:
            yield from _pictures(one, source, size, depth + 1)
    elif isinstance(value, dict) and depth < DEEP:
        wide, high = _number(value.get("width")), _number(value.get("height"))
        for key in ("url", "contentUrl"):
            found = list(_pictures(value.get(key), source, (wide or high) * (high or wide) or size, depth + 1))
            if found:
                yield from found
                return


def published(data: dict, source: str) -> str:
    """The picture in a page's recipe data: the largest when it gives sizes, else the first (its largest copy). "" when there is none."""
    found = list(_pictures(data.get("image"), source))
    if not found:
        return ""
    best = max(found, key=lambda x: x[0])[1]  # of equal ones max takes the first
    if not _SMALLER.search(best):
        return best
    # WordPress lists smaller copies first: "a-225x225.jpg", then "a.jpg". Only this same picture, and only addresses that the page gives.
    same = [url for _, url in found if _SMALLER.sub("", url) == _SMALLER.sub("", best)]
    return max(same, key=lambda url: int(m[1]) * int(m[2]) if (m := _SMALLER.search(url)) else float("inf"))


def mark(recipe: dict, url: str) -> str:
    """Stands for what someone saw: the picture, and the recipe as it was."""
    return hashlib.sha256(json.dumps([url, recipe["updatedAt"], recipe.get("orgURL")]).encode()).hexdigest()[:16]


def apply(client: MealieClient, store: SnapshotStore, recipe: dict, url: str, *, now: Callable[[], datetime] = utc_now) -> WriteResult:
    result = add_photo(client, store, recipe, url, now=now)
    still_fits(SuggestionStore(store.root.parent), recipe, result)
    return result


# --- asking -------------------------------------------------------------------------------


def _fits(data: dict) -> None:
    for x in data.values():
        if not isinstance(x["source"], str) or not isinstance(x["at"], str) or x["result"] not in (FOUND, NONE, FAILED):
            raise ValueError("an answer is damaged")
        if not isinstance(x.get("why", ""), str) or (x["result"] == FOUND) != bool(usable(x.get("url"))):
            raise ValueError("an answer is damaged")


class PhotoStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / FILE

    def get(self, recipe_id: str) -> dict | None:
        return (read_checked(self.path, _fits) or {}).get(recipe_id)

    def put(self, recipe_id: str, entry: dict | None) -> None:
        with file_lock(self.path):
            data = read_checked(self.path, _fits, strict=True) or {}
            data.pop(recipe_id, None)
            write_json(self.path, {**data, **({recipe_id: entry} if entry else {})})


def ask(client: MealieClient, store: PhotoStore, recipe: dict, now: Callable[[], datetime] = utc_now) -> dict:
    """Have Mealie read the recipe's page, and remember what came of it. Changes nothing in Mealie. Raises HttpError when it is about
    Mealie and not about the page."""
    source, before = source_of(recipe), store.get(recipe["id"])
    entry = {"source": source, "at": iso(now()), "result": FAILED}
    store.put(recipe["id"], {**entry, "why": CUT_OFF})
    try:
        data = client.scrape_page(source)
    except HttpError as exc:
        if exc.kind in (AUTH, FORBIDDEN, NOT_FOUND, REDIRECT):
            store.put(recipe["id"], before)
            raise
        entry["why"] = TOO_LONG if exc.kind == TIMEOUT or exc.status == 408 else NOT_READ
    else:
        if data is None:
            entry["why"] = NO_RECIPE
        else:
            url = published(data, source)
            entry.update({"result": FOUND, "url": url} if url else {"result": NONE})
    store.put(recipe["id"], entry)
    return entry
