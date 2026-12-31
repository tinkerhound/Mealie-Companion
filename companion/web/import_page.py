"""The page Import files: recipes from PDFs and photos, read by the AI that is set up in Mealie itself.

    files are chosen -> kept here, checked by their first bytes -> a list, and one yes -> a job sends them, one recipe at a time

This is the only place where Companion asks Mealie to make recipes, and it can cost AI money, so **nothing is ever sent twice by itself**: an item
is "sending" on disk before Mealie is asked. No clear answer, or a restart in between, makes it "not sure", and only a person sends that one again.

``<data>/imports/``: the files, under names made here, and ``list.json``:

    {"items": [{"id", "who": user id, "at", "fresh": see server.py, "tags": may Mealie make new ones, "state", "why", "slug", "name", "recipe": id,
                "files": [{"file": name here, "name": as shown, "kind", "size"}]}]}

One item is one recipe. A file goes when its recipe is there, when someone removes it, and after KEEP. A damaged list is put aside as
``list.json.damaged`` and the page says so for as long as KEEP; the files that were on it stay that long too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable

from .. import server
from ..config import Config
from ..history import IMPORTED, note_change, when
from ..httpclient import AUTH, BAD_RESPONSE, FORBIDDEN, NETWORK, NOT_SENT, REDIRECT, TIMEOUT, HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..people import IMPORT, SEE
from ..state import iso, stop_writes, write_lock
from ..step_names import DOUBLED, without_doubled
from ..store import Busy, Renames, SnapshotStore, check_rows, damaged_copies, file_lock, read_checked, whole, write_json
from ..writer import EditedMeanwhile, VerifyError, apply_change, not_chosen
from .blanks_page import NO_FILE, OTHER_MEALIE
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB = "import"
PATH = "/import"
NEED = IMPORT
FOLDER, FILE = "imports", "list.json"
MB = 1024 * 1024
MAX_FILE, MAX_FILES, MAX_ALL = 20 * MB, 30, 100 * MB  # one file; how many, and all together, for one person
MAX_BODY = MAX_ALL + MB  # with what a form adds to the files
MAX_PARTS = 200  # so that too many files get our words
KEEP = timedelta(days=7)
ORPHAN = timedelta(hours=1)  # a file that is on no list: cut off while it came in
LOCK_WAIT = 30
MAX_NAME = 60
WAITING, SENDING, MADE, FAILED, UNSURE = STATES = ("waiting", "sending", "made", "failed", "unsure")
JPG, PNG, WEBP, HEIC, PDF = "jpg", "png", "webp", "heic", "pdf"
KINDS = {JPG: "image/jpeg", PNG: "image/png", WEBP: "image/webp", HEIC: "image/heic", PDF: "application/pdf"}
LIMITS = f"At most {MAX_FILES} files, {MAX_FILE // MB} MB each and {MAX_ALL // MB} MB together."
TOO_MUCH = f"That is too much at once. {LIMITS} Nothing was kept or sent. Choose fewer files, or do it in parts."
DIFFERENT = "Nothing was sent: the list is different now from what you saw. Please look again."
CUT_OFF = "Companion could not note how this one ended, so it does not know whether the recipe is there."
_HEIC = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}


def kind_of(start: bytes) -> str:
    """What it is, by its first bytes. "" for anything else."""
    if start.startswith(b"\xff\xd8\xff"):
        return JPG
    if start.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if start[:4] == b"RIFF" and start[8:12] == b"WEBP":
        return WEBP
    if start[4:8] == b"ftyp" and start[8:12] in _HEIC:
        return HEIC
    return PDF if start.startswith(b"%PDF-") else ""


def shown_name(name: str) -> str:
    """A person's file name, only to show: without folders, control characters and text that turns around, and not too long."""
    return _short(re.split(r"[/\\]", name or "")[-1]) or "file"


def _short(name: str) -> str:
    name = " ".join("".join(" " if unicodedata.category(c) == "Cc" else c for c in name if c == "\u200d" or unicodedata.category(c) not in ("Cf", "Cs")).split())
    return (name if len(name) <= MAX_NAME else f"{name[:MAX_NAME - 13]}…{name[-12:]}")


# --- the list and the files ----------------------------------------------------------------------------------------


def _folder(data_dir: Path) -> Path:
    return Path(data_dir) / FOLDER


def _check(data: dict) -> None:
    check_rows(data["items"])
    for x in data["items"]:
        check_rows(x["files"])
        if x["state"] not in STATES or not x["files"] or not all(isinstance(x[k], str) for k in ("id", "who", "at", "fresh", "why", "slug", "name", "recipe")):
            raise ValueError("items")
        if not all(re.fullmatch(r"[0-9a-f]{32}", f["file"]) and f["kind"] in KINDS and isinstance(f["name"], str) and isinstance(f["size"], int) for f in x["files"]):
            raise ValueError("files")


def load(data_dir: Path) -> list[dict]:
    """Raises OSError when it is there and can't be read."""
    return (read_checked(_folder(data_dir) / FILE, _check, strict=True) or {"items": []})["items"]


def _damaged(data_dir: Path, now: datetime) -> list[str]:
    """The damaged lists that were put aside not longer than KEEP ago. (Putting it aside is the last change of such a file, st_ctime.)"""
    return [p.name for p in damaged_copies(_folder(data_dir) / FILE) if now.timestamp() - p.stat().st_ctime < KEEP.total_seconds()]


def _change(data_dir: Path, change: Callable[[list[dict]], Any]) -> Any:
    """``change`` gets the list and changes it in place."""
    folder = _folder(data_dir)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(folder / FILE, timeout=10):
        items = load(data_dir)
        out = change(items)
        write_json(folder / FILE, {"items": items})
    return out


def _delete(data_dir: Path, items: Iterable[dict]) -> None:
    for f in (f for x in items for f in x["files"]):
        (_folder(data_dir) / f["file"]).unlink(missing_ok=True)


def _keep(data_dir: Path, stream: BinaryIO, name: str) -> tuple[dict | None, str]:
    """(the file as it is kept, "") or (None, why not)."""
    start = stream.read(16)
    if not start:
        return None, f"{name}: the file is empty."
    kind = kind_of(start)
    if not kind:
        return None, f"{name}: this is not a JPG, PNG, WebP or HEIC photo, or a PDF."
    file = secrets.token_hex(16)
    path, size, part, same = _folder(data_dir) / file, 0, start, hashlib.sha256()
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            while part and size + len(part) <= MAX_FILE:
                out.write(part)
                same.update(part)
                size += len(part)
                part = stream.read(256 * 1024)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    if part:
        path.unlink(missing_ok=True)
        return None, f"{name}: bigger than {MAX_FILE // MB} MB."
    return {"file": file, "name": name, "kind": kind, "size": size, "same": same.hexdigest()}, ""


def add(config: Config, who: str, sent: list[tuple[str, BinaryIO]], *, together: bool, tags: bool, now: datetime) -> dict:
    """Keep these files, (name, stream) each. Nothing goes to Mealie yet. Returns what to tell the person. Raises CantDo."""
    if not sent:
        raise CantDo("Choose at least one file first.")
    data_dir, kept, refused, before = config.data_dir, [], [], []

    def room(items: list[dict]) -> None:
        files = [f for x in items if x["who"] == who and x["state"] != MADE for f in x["files"]]
        if len(files) + max(len(kept), len(sent) - len(refused)) > MAX_FILES or sum(f["size"] for f in files + kept) > MAX_ALL:
            raise CantDo(TOO_MUCH if not files else f"With the files that are on the list already, that is too much. {LIMITS} The new files were not kept.")
    try:
        _folder(data_dir).mkdir(parents=True, exist_ok=True, mode=0o700)
        there = load(data_dir)
        room(there)
        for name, stream in sent:
            file, why = _keep(data_dir, stream, shown_name(name))
            if file and file["same"] in {f.get("same") for f in kept + [f for x in there if x["who"] == who and x["state"] != MADE for f in x["files"]]}:
                _delete(data_dir, [{"files": [file]}])
                file, why = None, f"{file['name']}: this file is on the list already."
            elif file and any(file["same"] == f.get("same") for x in there if x["who"] == who for f in x["files"]):
                before.append(f"{file['name']}: a recipe was made of this file before. Remove it if you don't want a second one.")
            kept, refused = kept + [file] * bool(file), refused + [why] * bool(why)
            room(there)
        if refused and together:
            raise CantDo(" ".join(["Nothing was kept, because the files belong to one recipe and not all can be used.", *refused[:10]]))
        fresh = server.fresh_mark(data_dir)
        new = [{"id": secrets.token_hex(8), "who": who, "at": iso(now), "fresh": fresh, "tags": tags, "state": WAITING, "why": "", "slug": "", "name": "", "recipe": "", "files": files}
               for files in ([kept] if together else [[f] for f in kept]) if files]

        def put(items: list[dict]) -> None:
            room(items)  # someone may have two pages open
            items += new
        if new:
            _change(data_dir, put)
    except BaseException:
        _delete(data_dir, [{"files": kept}])
        raise
    if not kept:
        return {"text": "No file was kept.", "lines": refused, "bad": True}
    return {"text": f"{_n(len(kept), 'file')} added to the list. Nothing is in Mealie yet.", "lines": [f"Not added: {why}" for why in refused] + before, "bad": bool(refused)}


def remove(data_dir: Path, who: str, only: str = "", *, busy: Callable[[], bool]) -> None:
    """Take this person's files away, or only one of the list. Not while they are being sent."""
    def go(items: list[dict]) -> list[dict]:
        sending = busy()
        gone = [x for x in items if x["who"] == who and only in ("", x["id"]) and not (sending and x["state"] == SENDING)]
        items[:] = [x for x in items if x not in gone]
        return gone
    _delete(data_dir, _change(data_dir, go))


def clean(data_dir: Path, now: datetime, *, busy: Callable[[], bool]) -> None:
    """What is older than KEEP goes, and files that are on no list."""
    folder = _folder(data_dir)
    if not folder.is_dir():
        return

    def go(items: list[dict]) -> list[dict]:
        sending = busy()
        gone = [x for x in items if now - (when(x["at"]) or now) >= KEEP and not (sending and x["state"] == SENDING)]
        items[:] = [x for x in items if x not in gone]
        return gone
    if any(now - (when(x["at"]) or now) >= KEEP for x in load(data_dir)):
        _delete(data_dir, _change(data_dir, go))
    listed = {f["file"] for x in load(data_dir) if x["state"] != MADE for f in x["files"]}
    keep = KEEP if _damaged(data_dir, now) else ORPHAN  # else the files of a damaged list are gone before someone can look at it
    for path in folder.iterdir():
        if re.fullmatch(r"[0-9a-f]{32}", path.name) and path.name not in listed and now.timestamp() - path.stat().st_mtime >= keep.total_seconds():
            path.unlink(missing_ok=True)


# --- the page ------------------------------------------------------------------------------------------------------


def _n(count: int, thing: str) -> str:
    return f"{count} {thing}{'s' if count != 1 else ''}"


def _label(item: dict) -> str:
    names = [f["name"] for f in item["files"]]
    return names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"


def mark(items: Iterable[dict]) -> str:
    """Stands for what someone saw, and says yes to."""
    return hashlib.sha256(json.dumps([[x["id"], x["state"], x.get("tries", 0), x["tags"], [f["file"] for f in x["files"]]] for x in items]).encode()).hexdigest()[:24]


def _row(item: dict, link: Callable[[str], str], renamed: dict) -> dict[str, Any]:
    unsure = item["state"] in (SENDING, UNSURE)
    return {"id": item["id"], "label": _label(item), "state": UNSURE if unsure else item["state"], "why": CUT_OFF if item["state"] == SENDING else item["why"], "tags": item["tags"],
            "files": [{"name": f["name"], "size": f"{max(f['size'] / MB, 0.1):.1f} MB"} for f in item["files"]], "seen": mark([item]),
            "name": item["name"], "link": link(Renames.now_at(renamed, item["recipe"], item["slug"])) if item["slug"] else ""}


def mine(data_dir: Path, who: str) -> tuple[list[dict], list[dict]]:
    """(this person's items, those from before Companion started fresh with another Mealie)."""
    items, fresh = [x for x in load(data_dir) if x["who"] == who], server.fresh_mark(data_dir)
    return [x for x in items if x["fresh"] == fresh], [x for x in items if x["fresh"] != fresh]


def build(data_dir: Path, who: str, link: Callable[[str], str], now: datetime) -> dict[str, Any]:
    """For the template, while nothing of this person is being sent."""
    items, old = mine(data_dir, who)
    waiting, renamed = [x for x in items if x["state"] == WAITING], Renames(data_dir).all()
    rows = [_row(x, link, renamed) for x in items]
    return {"waiting": [r for r in rows if r["state"] == WAITING], "seen": mark(waiting), "done": [r for r in rows if r["state"] != WAITING],
            "failed": sum(r["state"] == FAILED for r in rows), "old": len(old), "any": bool(rows or old), "damaged": _damaged(data_dir, now)}


def question(data_dir: Path, who: str, item_id: str) -> dict[str, Any]:
    """Before one that may be in Mealie already goes on the list again. Raises CantDo."""
    found = [x for x in mine(data_dir, who)[0] if x["id"] == item_id and x["state"] in (SENDING, UNSURE)]
    if not found:
        raise CantDo(DIFFERENT)
    return _row(found[0], lambda slug: "", {})


def again(data_dir: Path, who: str, item_id: str, *, sure: str = "", busy: Callable[[], bool]) -> None:
    """Put what failed back on the list ("" = all of it). It is sent after the next yes. One that is not sure only with ``sure``: the mark of what the
    question showed. Raises CantDo."""
    ids = {x["id"] for x in mine(data_dir, who)[0]}

    def go(items: list[dict]) -> int:
        sending = busy()
        found = [x for x in items if x["id"] in ids and item_id in ("", x["id"]) and (x["state"] == FAILED or item_id and x["state"] in (SENDING, UNSURE) and sure == mark([x]) and not sending)]
        for x in found:
            x.update(state=WAITING, why="")
        return len(found)
    if not _change(data_dir, go):
        raise CantDo(DIFFERENT)


# --- sending -------------------------------------------------------------------------------------------------------


def ready(data_dir: Path, who: str, seen: str) -> list[str]:
    """The ids of what someone said yes to. Raises CantDo when the list is different now."""
    items = [x for x in mine(data_dir, who)[0] if x["state"] == WAITING]
    if not items or mark(items) != seen:
        raise CantDo(DIFFERENT)
    return [x["id"] for x in items]


def _said(exc: HttpError) -> str:
    """Mealie's own words about an error: {"detail": {"message": ...}}. The text can be cut off, so it is not read as JSON."""
    found = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)', exc.detail)
    try:
        text = " ".join(json.loads(f'"{found[1]}"').split()) if found else ""
    except ValueError:
        return ""
    return (text if len(text) <= 200 else text[:199] + "…") if whole(text) else ""


def _outcome(exc: HttpError) -> tuple[str, str, str]:
    """(the state of this one, why, why the others are not sent now or ""). Failed only when it is certain that Mealie made nothing."""
    if exc.status in (404, 405):
        why = "Your Mealie is too old for this. It needs a version that can make recipes from files with AI (v3.33.0 can)."
        return FAILED, why, why
    if exc.kind in (AUTH, FORBIDDEN):
        why = f"Mealie did not let Companion's account do this ({exc.status})."
        return FAILED, why, why
    if exc.kind in (REDIRECT, NOT_SENT):
        why = "Mealie can't be used at the address that is set for it."
        return FAILED, why, why
    if exc.status == 413:
        return FAILED, "Too big for Mealie, or for a proxy in front of it.", ""
    if exc.status and 400 <= exc.status < 500 and exc.status != 408:
        said = _said(exc)
        return FAILED, f"Mealie made no recipe of it. It said: {said}" if said else (
            f"Mealie made no recipe of it ({exc.status})." + (" Is an AI provider set up in Mealie, one that can read pictures?" if exc.status == 400 else " Try again later.")), ""
    why = {TIMEOUT: "Mealie did not answer in time.", NETWORK: "The connection to Mealie was lost.", BAD_RESPONSE: "Mealie gave an answer that Companion does not understand."}.get(
        exc.kind, f"Something went wrong in Mealie itself (error {exc.status or exc.kind}).")
    return UNSURE, f"{why} The recipe may be there all the same.", why


def send(config: Config, client: MealieClient, job: Job, ids: list[str], now: Callable[[], datetime], blocked: Callable[[], str]) -> dict:
    """The job, after a yes to the list. ``blocked``: why nothing may be sent now, asked again before each one."""
    data_dir, fresh, made, end = config.data_dir, server.fresh_mark(config.data_dir), [], ""
    counts = dict.fromkeys(STATES, 0)
    job.total, lost, before = len(ids), 0, set(_damaged(data_dir, now()))

    def look() -> str:
        return blocked() or (OTHER_MEALIE if server.fresh_mark(data_dir) != fresh else "")

    def update(item_id: str, **changes: Any) -> None:
        _change(data_dir, lambda items: [x.update(changes) for x in items if x["id"] == item_id])

    def claim(items: list[dict]) -> dict | None:
        found = next((x for x in items if x["id"] == item_id and x["state"] == WAITING), None)
        if found:
            found.update(state=SENDING, why="", tries=found.get("tries", 0) + 1)
        return found and dict(found)

    for item_id in ids:
        if job.about.get("stop"):
            end = "Stopped, as you asked."
            break
        try:
            if why := look():
                end = why
                break
            if not server.check(data_dir, client.current_user(), now()):  # also: does Mealie answer at all?
                end = server.question(data_dir) or server.ASKS
                break
            with write_lock(data_dir, timeout=LOCK_WAIT):  # only until it is noted: Mealie can take minutes
                if why := look():
                    end = why
                    break
                item = _change(data_dir, claim)
        except HttpError as exc:
            end = f"Mealie does not answer as it should ({exc.kind.replace('_', ' ')}), so nothing more was sent."
            break
        except Busy:
            end = "Companion is busy with a recipe. Try again in a minute."
            break
        except OSError as exc:
            log.error("Import files: %s", exc)
            end = NO_FILE
            break
        if item is None:  # removed since, or the list was damaged and started empty again
            job.done, lost = job.done + 1, lost + 1
            continue
        try:
            state, why, slug, name, recipe, end = *_send(client, _folder(data_dir), item), ""
        except HttpError as exc:
            log.warning("Import files: no recipe, or no clear answer from Mealie (%s)", exc.status or exc.kind)
            (state, why, end), slug, name, recipe = _outcome(exc), "", "", ""
        except OSError as exc:  # the file could not be read to its end
            log.error("Import files: %s", exc)
            state, why, slug, name, recipe, end = UNSURE, "Companion could not read the file to its end. The recipe may be there all the same.", "", "", "", NO_FILE
        counts[state] += 1
        if state in (MADE, UNSURE):
            source = "a file" if len(item["files"]) == 1 else f"{len(item['files'])} files"  # no names: everyone who may look sees this
            title = f"Made “{name}” from {source}" if state == MADE else f"Not sure whether a recipe was made from {source}: look in Mealie"
            note_change(data_dir, IMPORTED, ["Made by Mealie's AI. To undo this, delete the recipe in Mealie."] if state == MADE else [why], need=SEE, title=title)
        try:
            update(item_id, state=state, why=why, slug=slug, name=name, recipe=recipe)
            if state == MADE:
                _delete(data_dir, [item])
                _take_out_doubled(config, client, recipe, look, now)
        except (Busy, OSError) as exc:  # it stays "sending", so "not sure": never sent again by itself
            log.error("Import files: %s", exc)
            end = NO_FILE
        job.done += 1
        if end:
            break
    left, gone = len(ids) - job.done, ""
    if lost and set(_damaged(data_dir, now())) - before:
        left, gone = left + lost, "The list of files was damaged in the meantime. Choose the files that were not sent again."
    text = f"{_n(counts[MADE], 'new recipe')} in Mealie." if counts[MADE] else "No recipe was made, as far as Companion knows." if counts[UNSURE] else "No new recipes."
    text += (f" {counts[FAILED]} not made." if counts[FAILED] else "") + (f" {counts[UNSURE]} not sure: look in Mealie first." if counts[UNSURE] else "")
    return {"text": " ".join(filter(None, [text, end, f"{_n(left, 'recipe')} not sent." if left else "", gone])), "lines": [], "bad": bool(counts[FAILED] or counts[UNSURE] or gone or end and not job.about.get("stop"))}


def _send(client: MealieClient, folder: Path, item: dict) -> tuple[str, str, str, str, str]:
    """(state, why, slug, name, recipe id). Mealie gets names made here, with the ending that belongs to what the file is. Raises HttpError."""
    files = [(f"page-{n}.{f['kind']}", KINDS[f["kind"]], folder / f["file"]) for n, f in enumerate(item["files"], 1)]
    if not all(path.is_file() and os.access(path, os.R_OK) for _, _, path in files):
        return FAILED, "Companion can't read the file in its data folder any more. Remove it here and choose it again.", "", "", ""
    slug = client.create_from_files([f for f in files if f[1] != KINDS[PDF]], [f for f in files if f[1] == KINDS[PDF]], new_organizers=item["tags"])
    try:
        recipe = client.get_recipe(slug)
        return MADE, "", recipe["slug"], _short(str(recipe["name"])) or slug, str(recipe["id"])
    except (HttpError, KeyError, TypeError):  # it is there: Mealie gave its address
        return MADE, "", slug, slug, ""


def _take_out_doubled(config: Config, client: MealieClient, recipe_id: str, blocked: Callable[[], str], now: Callable[[], datetime]) -> None:
    """Mealie's AI can put the text of each step in its title too. Only in the recipe that was made just now, and whatever goes wrong here, that one is made."""
    if not recipe_id or config.part("steps").dry_run:
        return
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            if blocked():
                return
            recipe = client.get_recipe(recipe_id)
            old = recipe.get("recipeInstructions") or []
            if (steps := without_doubled(old)) != old and not not_chosen(recipe, config):
                apply_change(client, SnapshotStore(config.data_dir), recipe, {"recipeInstructions": steps}, feature=DOUBLED, now=now)
                log.info("Took the step titles that said the same as their step out of %r (undo with: undo %s)", recipe["name"], recipe["slug"])
    except VerifyError as exc:
        log.error("Import files: %s", exc)
        stop_writes(config.data_dir, str(exc), now())
    except EditedMeanwhile as exc:  # also: it has the tag that keeps Companion away
        log.info("Import files: the step titles stay (%s)", exc)
    except Exception as exc:
        log.warning("Import files: the step titles stay (%s: %s)", type(exc).__name__, exc)
