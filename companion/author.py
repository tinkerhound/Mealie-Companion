"""Who wrote a recipe: what the author published about themselves on the recipe's own page, kept with the recipe.

Mealie has no field for the author and throws the name away on import. Companion asks Mealie to read the page of the recipe's
source link (``orgURL``) once more (``MealieClient.scrape_page``) and takes the author from the recipe data (schema.org) in it. Nothing is
guessed: no name, no author. The site that published it is kept as the site.

Mealie only passes the recipe's own part of that data on. In some pages the author there is just a reference ({"@id": ...}) to a person
elsewhere in the page. When a person asked, Companion then reads the page itself, once (``page_itself.py``, handed to ``ask`` as ``visit``).
The service never does: it has no ``visit``, and only says that there is a name it did not get.

It is kept in the recipe's ``extras``, under ``KEY``, as text:

    {"authors": [{"name", "links": [...]?, "email"?}], "site": {"name", "links"?}?, "source": the page, "at": when it was read}

Mealie does not show extras to readers. The source link itself stays Mealie's own: it is never changed here.

``<data>/authors.json`` remembers what was asked, so that the service (``KEEP_AUTHOR``) asks once for each recipe, also when it failed:

    {id: {"source", "at", "result": "found" | "none" | "failed", "why"? (with "found": not every author could be read),
          "page"?: the title there, "found"?: as above,
          "more"?: what else the page says (page_data.py)}}

Everything from a web page, and everything read back from Mealie, goes through ``_who``: anyone can have written it.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .cleanup_feature import SuggestionStore
from .httpclient import AUTH, FORBIDDEN, NOT_FOUND, REDIRECT, TIMEOUT, HttpError
from .measure_feature import still_fits
from .mealie import MealieClient
from .state import iso
from .store import FAILED as NOT_WRITTEN, SnapshotStore, file_lock, read_checked, utc_now, write_json
from .writer import WriteResult, apply_change
from . import release

FEATURE = "author"
KEY = "mealieCompanionAuthor"
FILE = "authors.json"
FOUND, NONE, FAILED = "found", "none", "failed"
AUTHORS, LINKS = 5, 8
NAME_CHARS, LINK_CHARS, SOURCE_CHARS, SAVED_CHARS = 120, 300, 2000, 30_000
CUT_OFF, TOO_LONG = "Companion was stopped while the page was being read.", "The page took too long to answer."
NOT_READ, NO_RECIPE = "Mealie could not read the page.", "Mealie found no recipe on the page."
NOT_PASSED = "The page names an author, but Mealie does not pass the name on."
NO_VISIT, NOT_THERE = "Companion tried to look at the page itself:", "Companion looked at the page itself, but could not tell the name for sure there either."
PARTLY = "The page names another author whose name could not be read."
NODES = 100_000  # of a page's data, at most
_NO_ONE = re.compile(r"(?:WebSite|Page|Article|Posting|Recipe|Object|CreativeWork|Review|Blog|Comment|Book)$")  # their name is a title
_EMAIL = re.compile(r"[A-Za-z0-9._+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}")
_JOINERS = "\u200c\u200d"  # not to be seen, but some scripts need them


# --- what was published -----------------------------------------------------------------


def _texts(value: Any) -> list[str]:
    return [x for x in (value if isinstance(value, list) else [value]) if isinstance(x, str)]


def _plain(value: Any) -> list[str]:
    """Many sites write their names for a web page: "Tom &amp; Jo"."""
    out = []
    for text in _texts(value):
        try:
            out.append(html.unescape(text[:5000]))
        except ValueError:  # "&#111..." with thousands of digits
            pass
    return out


def clean(text: str) -> str:
    """On one line, without what can't be seen."""
    return " ".join("".join(c for c in " ".join(text[:5000].split()) if c.isprintable() or c in _JOINERS).split())


def _name(value: Any) -> str:
    """The name as it is written, or "" when it is not a name: a link, code, or far too long."""
    for text in _texts(value):
        text = clean(text)
        if 0 < len(text) <= NAME_CHARS and any(c.isalnum() for c in text) and not re.search(r"[<>]|^(?:https?:|www\.)", text, re.I):
            return text
    return ""


def web_link(value: Any, longest: int = LINK_CHARS) -> str:
    """The address, when it is a whole http(s) one that is safe to put on a page; else ""."""
    text = value.strip() if isinstance(value, str) else ""
    if not 0 < len(text) <= longest or any(not c.isprintable() or c.isspace() or c in '<>"\\' for c in text):
        return ""
    try:
        parts = urlsplit(text)
        parts.port  # a bad port raises here
    except ValueError:
        return ""
    ok = parts.scheme in ("http", "https") and "." in (parts.hostname or "").strip(".") and "@" not in parts.netloc
    return text if ok else ""


def _email(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    text = text[7:] if text[:7].lower() == "mailto:" else text
    return text if len(text) <= 254 and _EMAIL.fullmatch(text) else ""


def _who(data: Any, links: list, emails: list) -> dict | None:
    name = _name(data)
    if not name:
        return None
    good: dict[str, str] = {}
    for link in filter(None, map(web_link, links[:50])):
        good.setdefault(link.rstrip("/"), link)  # each once
    email = next((x for x in map(_email, emails[:50]) if x), "")
    return {"name": name, **({"links": list(good.values())[:LINKS]} if good else {}), **({"email": email} if email else {})}


def _published_who(data: Any) -> dict | None:
    if isinstance(data, str):
        return _who(_plain(data), [], [])
    if not isinstance(data, dict):
        return None
    same = _texts(data.get("sameAs"))
    return _who(_plain(data.get("name")), _texts(data.get("url")) + same, _texts(data.get("email")) + same)


def _given(data: dict) -> list:
    given = data.get("author")
    return (given if isinstance(given, list) else [given])[:50]


def _reference(one: Any) -> str:
    """The "@id" of an author who is only a reference, without a name that can be read; else ""."""
    ref = one.get("@id") if isinstance(one, dict) else None
    return ref if isinstance(ref, str) and 0 < len(ref) <= SOURCE_CHARS and not _published_who(one) else ""


def references(data: dict) -> list[str]:
    return list(dict.fromkeys(filter(None, map(_reference, _given(data)))))


def _whole(ref: str, page: str) -> str:
    """"#jane" is "https://example.com/pie#jane". "" for one that only means something in its own piece of data ("_:b0")."""
    if ref.startswith("_:"):
        return ""
    try:
        return ref if re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", ref) else urljoin(page, ref)
    except ValueError:
        return ref


def named(data: Any, refs: list[str], page: str) -> dict[str, dict]:
    """Who the references stand for, by exactly the same "@id" somewhere in the data of the page at this address. One that has no name
    there, or two different ones, is left out. So are all of them when there is too much data to look through."""
    whole = {ref: _whole(ref, page) for ref in refs}
    wanted: dict[str, list[dict]] = {x: [] for x in whole.values() if x}
    todo, seen = [data], 0
    while todo:
        one, seen = todo.pop(), seen + 1
        if seen > NODES:
            return {}
        if isinstance(one, dict):
            ref = one.get("@id")
            if isinstance(ref, str) and 0 < len(ref) <= SOURCE_CHARS and (ref := _whole(ref, page)) in wanted and not any(map(_NO_ONE.search, _texts(one.get("@type")))):
                who = _published_who(one)
                if who and "\ufffd" not in who["name"]:  # letters that could not be read
                    wanted[ref].append(who)
            one = list(one.values())
        todo += [x for x in reversed(one) if isinstance(x, (dict, list))]
    return {ref: next((x for x in found if x.get("links")), found[0]) for ref, w in whole.items()
            if (found := wanted.get(w)) and len({x["name"] for x in found}) == 1}


def published(data: dict, source: str, now: datetime, known: dict[str, dict] | None = None) -> dict | None:
    """What to keep of a page's recipe data. None: it does not say who wrote it. ``known``: who its references stand for."""
    authors: list[dict] = []
    for one in _given(data):
        who = _published_who(one) or (known or {}).get(_reference(one))
        if who and who not in authors:
            authors.append(who)
    if not authors:
        return None
    publisher = data.get("publisher")
    publisher = publisher[0] if isinstance(publisher, list) and publisher else publisher
    site = _published_who({k: publisher.get(k) for k in ("name", "url")} if isinstance(publisher, dict) else publisher)  # no more than that
    return {"authors": authors[:AUTHORS], **({"site": site} if site else {}), "source": source, "at": iso(now)}


def _checked(data: Any) -> dict | None:
    """What was kept, looked at again. None: not something that can be shown."""
    if not isinstance(data, dict) or not isinstance(data.get("authors"), list):
        return None

    def who(x: Any) -> dict | None:
        return _who(x.get("name"), _texts(x.get("links")), _texts(x.get("email"))) if isinstance(x, dict) else None
    authors, site = [a for a in map(who, data["authors"][:AUTHORS]) if a], who(data.get("site"))
    source, at = web_link(data.get("source"), SOURCE_CHARS), data.get("at")
    if not authors or not source or not isinstance(at, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", at):
        return None
    try:
        datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:  # month 13
        return None
    return {"authors": authors, **({"site": site} if site else {}), "source": source, "at": at}


# --- with the recipe --------------------------------------------------------------------


def raw(recipe: dict) -> str | None:
    """What is under Companion's key now, whatever it is."""
    value = (recipe.get("extras") or {}).get(KEY)
    return None if value is None else str(value)


def kept(recipe: dict) -> dict | None:
    text = raw(recipe)
    try:
        return _checked(json.loads(text)) if text and len(text) <= SAVED_CHARS else None
    except (ValueError, RecursionError):
        return None


def names(data: dict | None) -> str:
    return ", ".join(a["name"] for a in (data or {}).get("authors") or [])


def source_of(recipe: dict) -> str:
    """The recipe's own source link, "" when it is not a web address."""
    return web_link(recipe.get("orgURL"), SOURCE_CHARS)


def same(a: dict | None, b: dict | None) -> bool:
    """But for when it was read."""
    return bool(a and b) and {**a, "at": ""} == {**b, "at": ""}


def mark(recipe: dict, found: dict, *, version: bool = False) -> str:
    """Stands for what someone saw: what would be kept, and what it would replace. ``version``: and this version of the recipe."""
    return hashlib.sha256(json.dumps([found, raw(recipe), recipe.get("orgURL"), *([recipe["updatedAt"]] if version else [])]).encode()).hexdigest()[:16]


def apply(client: MealieClient, store: SnapshotStore, recipe: dict, found: dict, *, now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Only this one key of the extras changes; undo works. The caller looked whether it may replace what is there."""
    value = json.dumps(found, ensure_ascii=False)
    result = apply_change(client, store, recipe, {"extras": {**(recipe.get("extras") or {}), KEY: value}}, feature=FEATURE,
                          note={"markerValue": value}, now=now)  # so undo finds it when Mealie's answer got lost
    still_fits(SuggestionStore(store.root.parent), recipe, result)
    return result


def kept_before(store: SnapshotStore, recipe_id: str) -> bool:
    """Also when it was undone: the service does not add it again."""
    return any(snap.get("feature") == FEATURE and snap.get("status") != NOT_WRITTEN for _, snap in store.history(recipe_id))


# --- asking -------------------------------------------------------------------------------


def _fits(data: dict) -> None:
    for x in data.values():
        if not isinstance(x["source"], str) or not isinstance(x["at"], str) or x["result"] not in (FOUND, NONE, FAILED):
            raise ValueError("an answer is damaged")
        if not all(isinstance(x.get(k, ""), str) for k in ("why", "page")) or (x["result"] == FOUND) != (_checked(x.get("found")) is not None):
            raise ValueError("an answer is damaged")


def by_this_build(entry: dict) -> bool:
    """False: another version of Companion looked it up, and this one may find more."""
    return entry.get("build") == (release.BUILD.commit or release.BUILD.version)


class AuthorStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / FILE

    def get(self, recipe_id: str) -> dict | None:
        return (read_checked(self.path, _fits) or {}).get(recipe_id)

    def put(self, recipe_id: str, entry: dict | None) -> None:
        with file_lock(self.path):
            data = read_checked(self.path, _fits, strict=True) or {}
            data.pop(recipe_id, None)
            write_json(self.path, {**data, **({recipe_id: entry} if entry else {})})


def ask(client: MealieClient, store: AuthorStore, recipe: dict, now: Callable[[], datetime] = utc_now,
        visit: Callable[[str, list[str]], tuple[dict[str, dict], str]] | None = None) -> dict:
    """Have Mealie read the recipe's page, and remember what came of it. Changes nothing in Mealie. Raises HttpError when it is about
    Mealie and not about the page; then it does not count as asked. ``visit`` (``page_itself.look``): only when a person asked. It is used
    once at most, and only when an author is a reference without a name."""
    from . import page_data  # it imports this module
    source, before = source_of(recipe), store.get(recipe["id"])
    entry = {"source": source, "at": iso(now()), "result": FAILED, "build": release.BUILD.commit or release.BUILD.version}
    store.put(recipe["id"], {**entry, "why": CUT_OFF})  # first: a page that brings everything down is not asked again and again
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
            refs = references(data)
            known = named(data, refs, source) if refs else {}
            left, trouble, looked = [x for x in refs if x not in known], "", ""
            can = [x for x in left if _whole(x, source)]
            if can and visit:
                more, trouble = visit(source, can)
                known, left = {**known, **more}, [x for x in left if x not in more]
                looked = f" {NO_VISIT} {trouble}" if trouble else f" {NOT_THERE}"
            found = published(data, source, now(), known)
            if left:
                entry["why"] = PARTLY + (looked if trouble else "") if found else NOT_PASSED + looked
            entry.update({"result": FOUND, "found": found} if found else {"result": FAILED if left else NONE}, page=_name(_plain(data.get("name"))), more=page_data.taken(data))
    store.put(recipe["id"], entry)
    return entry
