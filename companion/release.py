"""Which build this is, whether there is a newer one, and the release notes.

- The image has a small file about itself, ``build.json``, made by the Dockerfile from what CI knows:
  ``{"repo", "ref", "commit", "date", "run"}``. A file and not environment variables: some tools that update a
  container copy the old variables along, and then the new build would say that it is the old one.
- "The latest" is the last build that *succeeded* for the same branch, by CI's own build number, so nobody is
  sent to an image that does not exist yet. For an image made from a version tag it is the latest release.
- Asking means one to three GETs to GitHub's public API, without any data about you, your recipes or your
  settings. With ``UPDATE_CHECK`` off, or for an image someone built by hand, nothing is ever asked.
- Everything GitHub sends is only shown, as plain text. Companion never updates itself.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .httpclient import BAD_RESPONSE, NOT_FOUND, HttpError, JsonClient
from .log import get_logger
from .state import iso
from .store import read_json, utc_now, write_json

log = get_logger("update")

HERE = Path(__file__).parent
GITHUB = "https://api.github.com"
WORKFLOW = "image.yml"
BRANCHES = ("dev", "main")  # the branches that make an image
UPDATE_FILE = "update.json"  # the last answer, in the data folder
EVERY, AFTER_TROUBLE = timedelta(hours=12), timedelta(hours=1)
BY_HAND = timedelta(minutes=1)  # between two uses of the button
TIMEOUT_S = 8
MAX_NOTES = 512 * 1024
MAX_NEWS = 200  # lines kept of what a newer build brings

_SHA = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?")
_MARKS = re.compile(r"\*\*(?P<b>.+?)\*\*|`(?P<code>[^`]+)`|\[(?P<link>[^\]]+)\]\([^)\s]*\)")

Notes = list[tuple[str, list[tuple[str, list[str]]]]]  # [(version, [(heading, [line])])]


# --- this build ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Build:
    repo: str = ""
    ref: str = ""  # the branch, or the tag of a release
    commit: str = ""
    date: datetime | None = None  # of the commit
    run: int = 0  # CI's number, higher = newer

    @property
    def known(self) -> bool:
        """Enough to know what to compare with."""
        return bool(self.repo and self.commit and (self.tagged or self.run and self.ref in BRANCHES))

    @property
    def tagged(self) -> bool:
        return bool(_TAG.fullmatch(self.ref))

    @property
    def version(self) -> str:
        return self.ref[1:] if self.tagged else __version__

    @property
    def short(self) -> str:
        return self.commit[:7]


def _time(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return t.astimezone(timezone.utc) if t.tzinfo else None  # git gives the time zone of whoever committed


def read_build(path: Path = HERE / "build.json") -> Build:
    """What is wrong or missing is left empty: then Companion says that it does not know its build."""
    try:
        d = json.loads(path.read_text("utf-8"))
        repo, ref, commit, run = (str(d.get(k) or "") for k in ("repo", "ref", "commit", "run"))
        return Build(repo if _REPO.fullmatch(repo) else "", ref, commit if _SHA.fullmatch(commit) else "",
                     _time(d.get("date")), int(run) if run.isdecimal() else 0)
    except (OSError, ValueError, AttributeError):
        return Build()


BUILD = read_build()


def in_short(build: Build | None = None) -> str:
    """For the log and the commands: "0.1.0 (dev, build e06ae76 of 2026-12-22)"."""
    b = build or BUILD
    if not b.commit:
        return b.version
    where = "" if b.tagged or not b.ref else f"{b.ref}, "
    return f"{b.version} ({where}build {b.short}{f' of {b.date:%Y-%m-%d}' if b.date else ''})"


# --- release notes ------------------------------------------------------------------------------------

def own_notes() -> str:
    """CHANGELOG.md of this build: in the image beside the code, in the source one folder up."""
    for path in (HERE / "CHANGELOG.md", HERE.parent / "CHANGELOG.md"):
        try:
            return path.read_text("utf-8")
        except (OSError, ValueError):
            continue
    return ""


def parse_notes(text: str) -> Notes:
    """The changelog as versions, headings and lines. What stands above the first version is left out."""
    out: Notes = []
    fresh = True  # the next text starts a line of its own
    for raw in text.splitlines():
        line = raw.strip()
        if raw.startswith("## "):
            out.append((line[3:].strip(), []))
        elif raw.startswith("### ") and out:
            out[-1][1].append((line[4:].strip(), []))
        elif line and out:
            if not out[-1][1]:
                out[-1][1].append(("", []))
            lines = out[-1][1][-1][1]
            if line.startswith(("- ", "* ")):
                lines.append(line[2:].strip())
            elif fresh or not lines:
                lines.append(line)
            else:
                lines[-1] += " " + line
            fresh = False
            continue
        fresh = True
    return [(version, _joined(parts)) for version, parts in out]


def _joined(parts: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
    """A heading that is there twice as one, in its first place. Without the empty ones."""
    out: dict[str, list[str]] = {}
    for heading, lines in parts:
        if lines:
            out.setdefault(heading, []).extend(lines)
    return list(out.items())


def news(old: str, new: str) -> list[tuple[str, list[str]]]:
    """The lines of the newer changelog that this build does not have, under their headings."""
    have = {line for _, parts in parse_notes(old) for _, lines in parts for line in lines}
    out: list[tuple[str, list[str]]] = []
    left = MAX_NEWS
    for _, parts in parse_notes(new):
        for heading, lines in parts:
            fresh = [line for line in lines if line not in have][:left]
            left -= len(fresh)
            if fresh:
                out.append((heading, fresh))
    return _joined(out)


def pieces(line: str) -> list[tuple[str, str]]:
    """A line as (kind, text), kind "b", "code" or "". Of a link only the words stay."""
    out, at = [], 0
    for m in _MARKS.finditer(line):
        if m.start() > at:
            out.append(("", line[at:m.start()]))
        out.append(("" if m.lastgroup == "link" else m.lastgroup, m[m.lastgroup]))
        at = m.end()
    if line[at:]:
        out.append(("", line[at:]))
    return out


# --- is there a newer one? ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Found:
    """What the last look found. ``newer`` is None as long as there is no answer."""
    newer: bool | None = None
    version: str = ""  # of a release
    commit: str = ""
    date: datetime | None = None
    news: tuple[tuple[str, tuple[str, ...]], ...] = ()
    answered: datetime | None = None  # the last time GitHub gave a good answer
    asked: datetime | None = None
    failed: bool = False  # the last try


def _version_key(tag: str) -> tuple:
    m = _TAG.fullmatch(tag)
    if not m:
        raise ValueError(f"not a version: {tag[:40]!r}")
    # A release comes after its own betas, and beta.10 after beta.9.
    beta = tuple((0, int(p), "") if p.isdecimal() else (1, 0, p) for p in m[4].split(".")) if m[4] else ()
    return int(m[1]), int(m[2]), int(m[3]), not beta, beta


class Updates:
    def __init__(self, data_dir: Path, *, now: Callable[[], datetime] = utc_now, build: Build | None = None,
                 github: str = GITHUB, notes: Callable[[], str] = own_notes):
        self.path = Path(data_dir) / UPDATE_FILE
        self.now, self.build, self.github, self.notes = now, BUILD if build is None else build, github, notes
        self._lock = threading.Lock()

    def found(self) -> Found:
        """From the file, never from the internet. A file about another build (before an update) does not count."""
        try:
            d = read_json(self.path)
            if d["of"] != self.build.commit:
                return Found()
            return Found(d["newer"] if isinstance(d["newer"], bool) else None, str(d["version"]), str(d["commit"]),
                         _time(d["date"]), tuple((str(h), tuple(str(x) for x in lines)) for h, lines in d["news"]),
                         _time(d["answered"]), _time(d["asked"]), bool(d["failed"]))
        except FileNotFoundError:
            return Found()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.debug("%s can't be read (%s): asking again", UPDATE_FILE, type(exc).__name__)
            return Found()

    def look(self, *, by_hand: bool = False) -> bool:
        """Ask GitHub if it is time to. True if it was asked."""
        if not self.build.known or not self._lock.acquire(blocking=False):
            return False
        try:
            old, now = self.found(), self.now()
            wait = BY_HAND if by_hand else AFTER_TROUBLE if old.failed else EVERY
            if old.asked and timedelta(0) <= now - old.asked < wait:
                return False
            try:
                new = self._ask(old, now)
            except (HttpError, ValueError, KeyError, TypeError, AttributeError) as exc:
                why = exc.kind if isinstance(exc, HttpError) else BAD_RESPONSE
                (log.debug if old.failed else log.info)("Could not look for a newer version (%s). Trying again later", why)
                new = replace(old, asked=now, failed=True)
            else:
                if new.newer and new.commit != old.commit:
                    log.info("There is a newer version of Companion: %s", new.version or f"build {new.commit[:7]}")
            self._save(new)
            return True
        finally:
            self._lock.release()

    def _ask(self, old: Found, now: datetime) -> Found:
        base = f"{self.github}/repos/{self.build.repo}"
        http = JsonClient(base, timeout=TIMEOUT_S, retries=0)
        version, commit, date, newer = (self._release if self.build.tagged else self._branch)(http)
        what: tuple = ()
        if newer and old.newer and old.commit == commit:  # its notes are here already
            what = old.news
        elif newer:
            raw = JsonClient(base, {"Accept": "application/vnd.github.raw+json"}, timeout=TIMEOUT_S, retries=0)
            text = raw.download(f"/contents/CHANGELOG.md?ref={commit}", limit=MAX_NOTES).decode("utf-8", "replace")
            what = tuple((h, tuple(lines)) for h, lines in news(self.notes(), text))
        return Found(newer, version, commit, date, what, now, now)

    def _branch(self, http: JsonClient) -> tuple[str, str, datetime | None, bool]:
        answer = http.request("GET", f"/actions/workflows/{WORKFLOW}/runs",
                              params={"branch": self.build.ref, "status": "success", "per_page": 20})
        # A pull request is tested too, but makes no image.
        runs = [r for r in answer["workflow_runs"] if r["event"] != "pull_request" and r["head_branch"] == self.build.ref]
        if not runs:
            return "", self.build.commit, self.build.date, False
        last = max(runs, key=lambda r: r["run_number"])
        commit = _sha(last["head_sha"])
        # Right after an update CI may still be busy with the last step of the build that runs here: then the
        # last one that is done is older.
        newer = last["run_number"] > self.build.run and commit != self.build.commit
        return "", commit, _time((last.get("head_commit") or {}).get("timestamp")), newer

    def _release(self, http: JsonClient) -> tuple[str, str, datetime | None, bool]:
        same = self.build.version, self.build.commit, self.build.date, False
        try:
            last = http.request("GET", "/releases/latest")
        except HttpError as exc:
            if exc.kind == NOT_FOUND:  # nothing is released yet
                return same
            raise
        tag = last["tag_name"]
        if _version_key(tag) <= _version_key(self.build.ref):
            return same
        commit = _sha(http.request("GET", f"/commits/{tag}")["sha"])
        return tag[1:], commit, _time(last.get("published_at")), True

    def _save(self, f: Found) -> None:
        def t(x: datetime | None) -> str | None:
            return iso(x) if x else None
        try:
            write_json(self.path, {"of": self.build.commit, "newer": f.newer, "version": f.version, "commit": f.commit,
                                   "date": t(f.date), "news": f.news, "answered": t(f.answered), "asked": t(f.asked),
                                   "failed": f.failed})
        except OSError as exc:
            log.warning("Cannot write %s: %s", UPDATE_FILE, exc)


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError("not a commit")
    return value
