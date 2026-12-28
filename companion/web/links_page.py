"""The page Source links: recipes whose web page is gone. It only tells: nothing is changed in Mealie, so it also works in a dry run.

Only when a person presses the button, as a job. ``source_links.py`` visits the addresses, each once however many recipes have it, at
most ``LIMIT`` in one go; the next go does the ones that were not asked yet, and what was clear in the last day is not asked again.

An address counts as gone when it was so twice in one go, the second time at the end and ``AGAIN`` seconds later or more (by a clock that nobody
can set), and when an address that does work was reached after it. So nothing is gone when it is Companion's own connection that is down.

``<data>/source-links.json``:

    {"at": the last look, "pages": {address: {"at", "result", "why", "sure"?: gone twice}},
     "copies": [ids of Easy to follow copies that are not in the list of pairs]}

The recipes come from Mealie's list each time the page is opened: a recipe with another address by now is not listed. Easy to follow copies are
left out, like on What's missing, and so are archived recipes (ARCHIVE_TAG).
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .. import server
from ..author import web_link
from ..config import Config
from ..easy import EasyStore
from ..httpclient import NOT_FOUND, HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..source_links import FINE, GONE, PRIVATE, UNSURE, Answer, Stopped, Visitor, address, site_of
from ..state import iso
from ..store import read_checked, write_json
from ..writer import has_tag
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB = "links"
FILE = "source-links.json"
LIMIT = 300
AGAIN = 120
SETTLED = timedelta(days=1)
STRIKES = 3  # so many times in a row a site gives trouble: then its other pages are not asked this time
SILENT = 10  # so many addresses in a row without any answer: is it Companion's own connection?
KINDS = {"": "Gone", UNSURE: "Not sure"}
LEFT_ALONE = "The site gave trouble a few times, so Companion did not ask for this page this time."
ONCE = "It looked gone once, and Companion did not ask again yet."
NO_PROOF = "It looked gone, but no other page could be opened either, so it may be Companion's own connection."
OFFLINE = "The sites gave no answer any more, so it looks like Companion's own internet connection or DNS is down, and nothing was found to be gone. Look again later."
NOTHING = "Nothing could be confirmed: the sites do not seem to exist any more, but no other page of your recipes answered either. So Companion can't tell whether they are gone or it could not look."


class Offline(Exception):
    pass


def _time(text: str) -> None:
    """Raises ValueError for anything but a time as ``iso`` writes it, in a year that a calendar can show in every time zone."""
    if not 1970 <= datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").year < 3000:
        raise ValueError("a time")


def _check(data: dict) -> None:
    if "at" in data:
        _time(data["at"])
    if not all(isinstance(x, str) for x in data["copies"]):
        raise ValueError("copies")
    for x in data["pages"].values():
        _time(x["at"])
        x["why"].encode()  # text that can be shown
        if x["result"] not in (FINE, GONE, UNSURE):
            raise ValueError("pages")


def load(data_dir: Path) -> dict:
    return read_checked(Path(data_dir) / FILE, _check) or {"pages": {}, "copies": []}


def is_gone(x: dict) -> bool:
    return x["result"] == GONE and x.get("sure") is True


def _todo(there: dict, pages: dict, now: datetime) -> list[str]:
    """Never asked first, then the longest ago; the sites take turns."""
    recent, last = iso(now - SETTLED), iso(now)
    asked = {u: pages[u]["at"] if u in pages and pages[u]["at"] <= last else "" for u in there}  # from the future: the clock was wrong
    due = [u for u in there if asked[u] < recent or not (pages[u]["result"] == FINE or is_gone(pages[u]))]
    due.sort(key=lambda u: asked[u])
    turn, out = Counter(), []
    for url in due[:LIMIT]:
        turn[site_of(url)] += 1
        out.append((turn[site_of(url)], url))
    return [url for _, url in sorted(out, key=lambda x: x[0])]


class _Round:
    """The visits of one look. ``pages`` gets an answer once it can be believed; until then it is in ``held``."""

    def __init__(self, pages: dict, job: Job, visitor: Visitor, now: Callable[[], datetime]):
        self.pages, self.job, self.visitor, self.now = pages, job, visitor, now
        self.held: dict[str, dict] = {}
        self.strikes: Counter = Counter()
        self.good = [u for u, x in pages.items() if x["result"] == FINE]
        self.answered, self.silent = False, 0
        self.gone: dict[str, float] = {}  # address -> when it was gone, by the clock that can't be set
        self.second = False  # is this the second time?

    def ask(self, urls: list[str]) -> None:
        """Raises Stopped or Offline."""
        for url in urls:
            self.visitor.wait(0)
            if self.strikes[site_of(url)] >= STRIKES:
                self.pages[url] = {"at": iso(self.now()), "result": UNSURE, "why": LEFT_ALONE}
            else:
                self._note(url, self.visitor.visit(url))
            self.job.done += 1
        if self.held:
            if self.connected():
                self.pages.update(self.held)
            elif not self.answered:
                self._lost()
            else:
                self._unproven()
            self.held.clear()

    def _unproven(self) -> None:
        for url, x in self.held.items():
            self.gone.pop(url, None)
            self.pages.setdefault(url, {"at": x["at"], "result": UNSURE, "why": NO_PROOF if x["result"] == GONE else x["why"]})

    def _lost(self) -> None:
        only_names = not self.good and all(x["result"] == GONE for x in self.held.values())
        self._unproven()
        raise Offline(NOTHING if only_names else OFFLINE)

    def _note(self, url: str, answer: Answer) -> None:
        name, x, before = site_of(url), {"at": iso(self.now()), "result": answer.result, "why": answer.why}, self.pages.get(url)
        self.strikes[name] = (STRIKES if answer.status == 429 else self.strikes[name] + 1) if answer.trouble else 0
        if answer.result == GONE:
            self.gone[url] = time.monotonic()
            x["sure"] = self.second or bool(before and is_gone(before))
        if answer.result == GONE or not answer.status and answer.why != PRIVATE:
            self.held[url] = x
        else:
            self.pages[url] = x
        if answer.result == FINE:
            self.good.insert(0, url)
            self.pages.update(self.held)
            self.held.clear()
        if answer.status:
            self.answered, self.silent = True, 0
        elif answer.why != PRIVATE:
            self.silent += 1
            if self.silent >= SILENT:
                if not self.connected():
                    self._lost()
                self.pages.update(self.held)
                self.held.clear()
                self.silent = 0

    def connected(self) -> bool:
        """Can a page that was there before still be opened? Then the trouble is not Companion's own connection."""
        one_each = {site_of(u): u for u in reversed(self.good)}  # the latest of each site
        return any(self.visitor.visit(u).result == FINE for u in list(reversed(one_each.values()))[:3])


def look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    """The job. What was asked before a stop counts."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, store = server.fresh_mark(config.data_dir), EasyStore(config.data_dir)
    data = load(config.data_dir)
    pages, note = data["pages"], {"text": ""}

    def same() -> bool:
        return server.fresh_mark(config.data_dir) == fresh and not server.question(config.data_dir)

    try:
        recipes = {r["id"]: r for r in client.iter_recipes() if not has_tag(r, config.archive_tag)}
        data["copies"] = [rid for rid in data["copies"] if rid in recipes]
        for rid in store.copy_ids() | set(data["copies"]):
            recipes.pop(rid, None)
        there = {url: True for r in recipes.values() if (url := address(r))}
        for url in pages.keys() - there.keys():
            del pages[url]
        todo = _todo(there, pages, now())
        job.total = len(todo)
        visitor = Visitor(lambda: job.about.get("stop"))
        visits = _Round(pages, job, visitor, now)
        try:
            visits.ask(todo)
            again = [u for u in todo if u in visits.gone and pages.get(u, {}).get("result") == GONE]
            if again:
                job.about["again"] = True
                job.total += len(again)
                visits.second = True
                visitor.wait(max(visits.gone[u] for u in again) + AGAIN - time.monotonic())
                visits.ask(again)
        except Stopped:
            note = {"text": "Stopped, as you asked. What was asked already is kept, and the next look goes on from there.", "lines": [], "bad": False}
        except Offline as exc:
            if pages:
                data.setdefault("at", iso(now()))
            raise CantDo(str(exc)) from None
        if not todo and there:
            note = {"text": "Every address was asked in the last 24 hours, so Companion did not visit the sites again.", "lines": [], "bad": False}
        for rid, r in recipes.items():  # a copy that is only known by what is written in it
            if pages.get(address(r), {}).get("result", FINE) != FINE:
                try:
                    if store.is_copy(client.get_recipe(rid)):
                        data["copies"].append(rid)
                except HttpError as exc:
                    if exc.kind != NOT_FOUND:
                        raise
        if not same():
            raise CantDo("Companion was connected to another Mealie in the meantime, so this look does not count.")
        data["at"] = iso(now())
        return note
    finally:
        if same():
            write_json(Path(config.data_dir) / FILE, data)


def build(config: Config, client: MealieClient, *, kind: str, shown: int, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any] | None:
    """The last result, for the recipes as they are in Mealie now; None if nobody looked yet. Raises HttpError."""
    data = load(config.data_dir)
    if "at" not in data:
        return None
    pages, copies = data["pages"], EasyStore(config.data_dir).copy_ids() | set(data["copies"])
    urls, rows, other = set(), {k: [] for k in KINDS}, 0
    for r in client.iter_recipes():
        url = address(r)
        if r["id"] in copies or has_tag(r, config.archive_tag):
            continue
        if not url:
            other += bool(str(r.get("orgURL") or "").strip())
            continue
        urls.add(url)
        x = pages.get(url)
        if x and x["result"] != FINE:
            gone = is_gone(x)
            rows["" if gone else UNSURE].append({"name": r["name"] or r["slug"], "link": link(r["slug"]), "url": url, "opens": bool(web_link(url, len(url))), "at": at(x["at"]),
                                                 "why": ONCE if x["result"] == GONE and not gone else x["why"]})
    wanted, looked = sorted(rows[kind], key=lambda x: x["name"].casefold()), at(data["at"])
    return {"at": looked[:1].lower() + looked[1:], "count": len(urls), "waiting": sum(u not in pages for u in urls), "gone": len(rows[""]), "other": other,
            "filters": [{"kind": k, "word": word, "count": len(rows[k])} for k, word in KINDS.items()],
            "rows": wanted[:shown], "left": max(0, len(wanted) - shown)}
