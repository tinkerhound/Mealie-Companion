"""The page Names of foods: the foods in Mealie whose name is not written as FOOD_NAMES says, and one yes to rename them. With RENAME_FOODS the
service does the same by itself (``by_itself``).

Only capitals of ``name`` and ``pluralName`` ever change (``food_case.styled``). Recipes point to a food by its id, so no recipe is written. Asking,
reading again, saving and comparing go as on the page Fill in the blanks. Two foods with the same name are never renamed into each other.

Two files in the data folder:

``food-originals.json``, how each food was called before Companion, saved before Mealie is changed and never cleaned up:
    {"foods": {food id: {"name", "plural", "at", "done": whether it has a name from Companion now}}}
Each style is made from that name and not from the present one, so that "OLIVE OIL" can become "Fage yogurt" again. A food that a person gave other
letters since starts anew. A damaged file stays where it is, and nothing is renamed then.

``food-names.json``:
    {"renamed": [{"n", "at", "by", "items": [{"id", "name", "plural", "to", "toPlural"}]}], the newest last: what Undo can take back
     "keep": {food id: name}, "Not this one"; "refused": {food id: {"name", "to"}}, what Mealie did not take; "auto": {"at", "text"}, why the service waits}
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import actor, server
from ..catalog import Catalog
from ..config import Config
from ..food_case import AS_WRITTEN, styled
from ..history import FOODS_RENAMED, note_change
from ..httpclient import HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..people import SEE
from ..plain_words import CHOICES
from ..same_names import FOOD, tidy
from ..state import iso
from ..store import Busy, check_rows, file_lock, read_checked, read_json, whole, write_json
from . import blanks_page
from .blanks_page import DIFFERENT, NO_FILE, TOLD, _each, _End, _has, _Left, _NotSaved, _read, _save, _sound
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB = "food-names"
FILE, ORIGINALS = "food-names.json", "food-originals.json"
RENAME, UNDO, RESTORE = "rename", "undo", "restore"  # what the job is doing
FIRST, MOST = 100, 300  # foods on the page; more would make the form of the question too big
BIG = 20  # by itself, more than this in one go only with a backup of Mealie
SHOWN = 5  # names in a message
OTHER_STYLE = "The way food names are written was changed in Settings in the meantime."
BAD_ORIGINALS = f"The saved original names ({ORIGINALS} in Companion's data folder) can't be read, so no food is renamed. The file stays as it is. Put back a good copy of it, or move it away: then Companion saves the names as they are at that moment."


class OriginalsBad(OSError):
    """The file is there and can't be used."""

    def __init__(self):
        super().__init__(BAD_ORIGINALS)


# --- the files ---------------------------------------------------------------------------------------------------


def _check(data: dict) -> None:
    if not isinstance(data.get("last", 0), int) or not all(isinstance(x, str) for x in data["keep"].values()):
        raise ValueError("keep")
    if not all(isinstance(x[k], str) for x in data["refused"].values() for k in ("name", "to")) or not all(isinstance(x, str) for x in data["auto"].values()):
        raise ValueError("refused")
    check_rows(data["renamed"])
    for x in data["renamed"]:
        check_rows(x["items"])
        if not isinstance(x["n"], int) or not isinstance(x["at"], str) or not all(map(_is_row, x["items"])):
            raise ValueError("renamed")


def _is_row(row: dict) -> bool:
    return set(row) == {"id", "name", "plural", "to", "toPlural"} and all(isinstance(row[k], str) for k in ("id", "name", "to")) and all(
        row[k] is None or isinstance(row[k], str) for k in ("plural", "toPlural"))


def load(data_dir: Path) -> dict:
    """Raises OSError when it is there and can't be read."""
    return read_checked(Path(data_dir) / FILE, _check, strict=True) or {"renamed": [], "keep": {}, "refused": {}, "auto": {}}


def _change(data_dir: Path, change: Callable[[dict], None]) -> None:
    with file_lock(Path(data_dir) / FILE, timeout=10):
        data = load(data_dir)
        change(data)
        data["last"] = _last_number(data)
        data["renamed"] = [x for x in data["renamed"] if x["items"]]
        write_json(Path(data_dir) / FILE, data)


def _last_number(data: dict) -> int:
    return max([data.get("last") or 0, *(x["n"] for x in data["renamed"])])


def _drop(data: dict, food_id: str) -> None:
    for x in data["renamed"]:
        x["items"] = [i for i in x["items"] if i["id"] != food_id]


def originals(data_dir: Path) -> dict[str, dict] | None:
    """None: nothing was saved yet. Raises OriginalsBad."""
    try:
        foods = read_json(Path(data_dir) / ORIGINALS)["foods"]
        if not all(isinstance(k, str) and isinstance(x["name"], str) and isinstance(x["at"], str) and isinstance(x["done"], bool)
                   and (x["plural"] is None or isinstance(x["plural"], str)) for k, x in foods.items()):
            raise ValueError("foods")
        return foods
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        log.error("%s can't be used (%s)", ORIGINALS, type(exc).__name__)
        raise OriginalsBad() from None


def _remember(data_dir: Path, foods: list[dict], food: dict, at: str) -> None:
    """How ``food`` is called now is safely on disk after this. The first time, that of all ``foods`` too."""
    path = Path(data_dir) / ORIGINALS
    with file_lock(path, timeout=10):
        saved = originals(data_dir)
        if saved is None:
            saved = {f["id"]: {"name": f["name"], "plural": _plural(f), "at": at, "done": False} for f in _sound(foods)}
        was = saved.get(food["id"])
        if was is None or not was["done"] or not _same(was["name"], food["name"]):  # the last: a person gave it another name, and it starts anew
            saved[food["id"]] = {"name": food["name"], "plural": _plural(food), "at": at, "done": True}
            write_json(path, {"foods": saved})


def _not_done(data_dir: Path, food_id: str) -> None:
    """It has its original name again."""
    path = Path(data_dir) / ORIGINALS
    with file_lock(path, timeout=10):
        saved = originals(data_dir) or {}
        if food_id in saved:
            saved[food_id]["done"] = False
            write_json(path, {"foods": saved})


def as_csv(data_dir: Path) -> str:
    """The saved names, for a spreadsheet: a name that starts like a formula gets an apostrophe there."""
    out = io.StringIO()
    rows = csv.writer(out)
    rows.writerow(["name", "plural", "saved", "id"])
    for food_id, x in sorted((originals(data_dir) or {}).items(), key=lambda x: x[1]["name"].casefold()):
        rows.writerow([f"'{v}" if v[:1] in tuple("=+-@\t\r") else v for v in (x["name"], x["plural"] or "", x["at"], food_id)])
    return "\ufeff" + out.getvalue()


# --- which foods ---------------------------------------------------------------------------------------------------


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def _plural(food: dict) -> str | None:
    return food["pluralName"] if isinstance(food.get("pluralName"), str) and food["pluralName"] else None


def _first_name(food: dict, saved: dict[str, dict]) -> tuple[str, str | None]:
    """The name to make a style from: the original one, as long as the food still has the same letters."""
    was, plural = saved.get(food["id"]), _plural(food)
    if not was or not was["done"] or not _same(was["name"], food["name"]):
        return food["name"], plural
    return was["name"], was["plural"] if plural and was["plural"] and _same(was["plural"], plural) else plural


def _row(food: dict, name: str, plural: str | None) -> dict:
    return {"id": food["id"], "name": food["name"], "plural": _plural(food), "to": name, "toPlural": plural}


def _target(food: dict, style: str, saved: dict[str, dict]) -> dict:
    name, plural = _first_name(food, saved)
    return _row(food, styled(name, style), styled(plural, style) if plural else plural)


def _differs(row: dict) -> bool:
    return (row["name"], row["plural"]) != (row["to"], row["toPlural"])


def plan(foods: list[dict], style: str, saved: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """(what to rename, what has a twin: another food with the new name, plural or alias, whatever its capitals)."""
    if style == AS_WRITTEN:
        return [], []
    named: dict[str, dict[str, str]] = {}
    for f in foods:
        for name in Catalog.food_names(f):
            named.setdefault(tidy(name).casefold(), {})[f["id"]] = f.get("name") or "?"
    rows, twins = [], []
    for f in _sound(foods):
        row = _target(f, style, saved)
        if _differs(row):
            others = {i: n for name in (row["to"], row["toPlural"]) if name for i, n in named.get(tidy(name).casefold(), {}).items() if i != f["id"]}
            twins.append({**row, "others": sorted(others.values(), key=str.casefold)}) if others else rows.append(row)
    return sorted(rows, key=lambda r: r["name"].casefold()), sorted(twins, key=lambda r: r["name"].casefold())


def _to_do(foods: list[dict], style: str, data: dict, saved: dict[str, dict]) -> list[dict]:
    """What the service renames by itself: not what a person keeps, or gave its old name again in Mealie, nor what Mealie did not take."""
    given = {i["id"]: i for x in data["renamed"] for i in x["items"]}
    return [r for r in plan(foods, style, saved)[0] if r["id"] not in data["keep"] and (data["refused"].get(r["id"]) or {}).get("to") != r["to"]
            and not (r["id"] in given and (given[r["id"]]["to"], given[r["id"]]["name"]) == (r["to"], r["name"]))]


def _back(foods: list[dict], saved: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """(the foods to give their original name again, what is left alone and why)."""
    there, rows, left = {f["id"]: f for f in _sound(foods)}, [], []
    for food_id, was in saved.items():
        if not was["done"]:
            continue
        if food_id not in there:
            left.append(f"{tidy(was['name'])}: deleted or merged in Mealie.")
        elif not _same(was["name"], there[food_id]["name"]):
            left.append(f"{tidy(was['name'])}: someone called it “{tidy(there[food_id]['name'])}” since.")
        elif _differs(row := _row(there[food_id], *_first_name(there[food_id], saved))):
            rows.append(row)
    return sorted(rows, key=lambda r: r["to"].casefold()), sorted(left, key=str.casefold)


def build(config: Config, client: MealieClient, *, shown: int, at: Callable[[str], str]) -> dict[str, Any]:
    """For the template. Mealie is only read. Raises HttpError, or OSError for the own files."""
    data, saved, foods = load(config.data_dir), originals(config.data_dir), client.list_foods()
    rows, twins = plan(foods, config.food_names, saved or {})
    rows, there = [r for r in rows if r["id"] not in data["keep"]], {f["id"] for f in foods}
    return {"rows": [_shown(r) for r in rows[:shown]], "count": len(rows), "left": max(0, len(rows) - shown), "more": shown < MOST, "twins": [{**_shown(r), "others": ", ".join(map(tidy, r["others"]))} for r in twins],
            "keep": sorted(({"id": k, "name": tidy(n)} for k, n in data["keep"].items() if k in there), key=lambda x: x["name"].casefold()), "refused": {r["id"] for r in rows if (data["refused"].get(r["id"]) or {}).get("to") == r["to"]},
            "auto": data["auto"].get("text", "") if config.rename_foods else "", "saved": len(saved or {}), "back": len(_back(foods, saved or {})[0]),
            "renamed": [{**x, "at": at(x["at"]), "items": [_shown(i) for i in x["items"]]} for x in reversed(data["renamed"])]}


def _shown(row: dict) -> dict:
    return {**{k: tidy(v) for k, v in row.items() if k in ("name", "plural", "to", "toPlural")}, "id": row["id"], "both": row["plural"] != row["toPlural"]}


def style_name(style: str) -> str:
    return CHOICES["FOOD_NAMES"][style][0]


def how_many(config: Config, client: MealieClient, style: str) -> tuple[int, int, int]:
    """(so many foods RENAME_FOODS would rename with this style, of so many, so many have a twin). Raises HttpError, OSError."""
    foods, saved = client.list_foods(), originals(config.data_dir) or {}
    return len(_to_do(foods, style, load(config.data_dir), saved)), len(foods), len(plan(foods, style, saved)[1])


# --- the question, and doing it ------------------------------------------------------------------------------------


def question(client: MealieClient, config: Config, ids: list[str]) -> dict[str, Any]:
    """What was ticked, as Mealie has it now. Raises CantDo."""
    there = {r["id"]: r for r in plan(client.list_foods(), config.food_names, originals(config.data_dir) or {})[0]}
    rows = [there[i] for i in dict.fromkeys(ids) if i in there]
    if not rows:
        raise CantDo("Nothing to rename. " + ("These foods are different now." if ids else "Tick at least one first."))
    gone = len(set(ids)) - len(rows)
    return {"do": RENAME, "count": len(rows), "rows": [_shown(r) for r in rows], "left": [f"{gone} that {'is' if gone == 1 else 'are'} different now."] if gone else [], "picks": json.dumps(rows, ensure_ascii=False)}


def question_back(client: MealieClient, config: Config) -> dict[str, Any]:
    """All original names. Raises CantDo."""
    rows, left = _back(client.list_foods(), originals(config.data_dir) or {})
    if not rows:
        raise CantDo("Nothing to put back: every food that Companion renamed has its original name, or was changed since.")
    return {"do": RESTORE, "count": len(rows), "rows": [_shown(r) for r in rows], "left": left[:TOLD] + ([f"And {len(left) - TOLD} more."] if len(left) > TOLD else []), "picks": ""}


def picks(text: str) -> list[dict]:
    """The question comes back with what it showed. Raises CantDo."""
    try:
        rows = json.loads(text)
        check_rows(rows)
        if not rows or not all(_is_row(r) and whole(r) for r in rows):
            raise ValueError("picks")
    except (ValueError, TypeError, RecursionError):
        raise CantDo(DIFFERENT) from None
    return rows


def why_not(config: Config | None) -> str:
    """Why nothing may be renamed now."""
    return blanks_page.why_not(config and config.part("ingredients"))


def _values(name: str, plural: str | None) -> dict[str, str]:
    return {"name": name, **({"pluralName": plural} if plural else {})}


def _told(config: Config, job: Job, title: str, first: str, done: list[dict], left: list[str], end: str) -> dict:
    stopped, count = bool(job.about.get("stop")), f"{len(done)} food{'s' if len(done) != 1 else ''}"
    if done or end and not (stopped or job.about.get("auto")):
        note_change(config.data_dir, FOODS_RENAMED, [*([first] if done else []), *(f"{tidy(r['name'])} → {tidy(r['to'])}" for r in done[:35]), *([f"And {len(done) - 35} more."] if len(done) > 35 else []),
                                                     *([end] if end else [])], need=SEE, title=f"{title} {count}" if done else "No food was renamed")
    more = [f"And {len(left) - TOLD} more."] if len(left) > TOLD else []
    return {"text": f"{f'{title} {count}.' if done else 'Nothing was changed.'} {end}".strip(), "lines": ([f"{len(left)} left as {'it is' if len(left) == 1 else 'they are'}:"] if left else []) + left[:TOLD] + more, "bad": bool(end) and not stopped}


def rename(config: Config, client: MealieClient, job: Job, rows: list[dict], now: Callable[[], datetime], blocked: Callable[[], str]) -> dict:
    """The job, after a yes to ``question`` or by the service itself. ``blocked``: why nothing may be changed now, asked again before each one."""
    data_dir, number, foods, style = config.data_dir, _last_number(load(config.data_dir)) + 1, client.list_foods(), config.food_names
    twins, who = {r["id"] for r in plan(foods, style, originals(data_dir) or {})[1]}, actor.current().name

    def one(row: dict) -> None:
        was = _read(client, FOOD, row["id"])
        if (was["name"], _plural(was)) != (row["name"], row["plural"]):
            raise _Left(f"it is called “{tidy(was['name'])}” now." if was["name"] != row["name"] else "its plural is different now.")
        try:
            if _target(was, style, originals(data_dir) or {}) != row or not _differs(row):
                raise _Left("it would get another name now.")
            if row["id"] in twins:
                raise _Left("another food has that name already.")
            if row["id"] in load(data_dir)["keep"]:
                raise _Left("someone chose to keep it as it is.")
            _remember(data_dir, foods, was, iso(now()))  # before anything else is changed
        except OriginalsBad as exc:
            raise _End(str(exc)) from None

        def note(data: dict) -> None:  # before it is saved, so that Undo knows it whatever happens
            _drop(data, row["id"])
            data["refused"].pop(row["id"], None)
            if not data["renamed"] or data["renamed"][-1]["n"] != number:
                data["renamed"].append({"n": number, "at": iso(now()), "by": who, "items": []})
            data["renamed"][-1]["items"].append(row)

        def refused(data: dict) -> None:
            _drop(data, row["id"])
            data["refused"][row["id"]] = {"name": row["name"], "to": row["to"]}
        _change(data_dir, note)
        try:
            _save(client, FOOD, was, _values(row["to"], row["toPlural"]))
        except _Left:
            _change(data_dir, refused)
            raise
        except _NotSaved as exc:  # Mealie said yes and has another name, or fails on this one: not again and again
            _change(data_dir, refused)
            raise _Left(f"{exc} Companion does not try this one again by itself.") from None
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Renamed", f"Only capitals changed. {style_name(style)}. Undo is on the page Names of foods.", done, left, end)


def undo(config: Config, client: MealieClient, job: Job, number: int, only: str, blocked: Callable[[], str]) -> dict:
    """The job: the name of before that time again, for all or only one. Only where it still has what Companion gave it. It counts as "Not this
    one": else the service would rename it again at its next check."""
    rows = [{**i, "name": i["to"], "plural": i["toPlural"], "to": i["name"], "toPlural": i["plural"]}
            for x in load(config.data_dir)["renamed"] if x["n"] == number for i in x["items"] if not only or i["id"] == only]
    if not rows:
        raise CantDo("Nothing was changed: that was taken back already.")

    def one(row: dict) -> None:
        def forget(data: dict) -> None:
            _drop(data, row["id"])
        try:
            was = _read(client, FOOD, row["id"])
            if not _has(was, _values(row["name"], row["plural"])):
                raise _Left(f"it does not have the name any more that Companion gave it, but “{tidy(was['name'])}”.")
        except _Left:
            _change(config.data_dir, forget)
            raise
        _change(config.data_dir, lambda data: data["keep"].update({row["id"]: row["to"]}))  # first: the service must not come in between
        try:
            _save(client, FOOD, was, _values(row["to"], row["toPlural"]))
        except (_Left, _End) as exc:
            if not getattr(exc, "saved", False):
                _change(config.data_dir, lambda data: data["keep"].pop(row["id"], None))
            raise
        _after(config, forget)
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Took back the names of", "They have the name of before, and Companion does not rename them again by itself.", done, left, end)


def restore(config: Config, client: MealieClient, job: Job, blocked: Callable[[], str]) -> dict:
    """The job: every food that Companion ever renamed gets the name again that it had before Companion."""
    rows, left_before = _back(client.list_foods(), originals(config.data_dir) or {})

    def one(row: dict) -> None:
        was = _read(client, FOOD, row["id"])
        try:
            if _row(was, *_first_name(was, originals(config.data_dir) or {})) != row:
                raise _Left(f"it was changed in Mealie: “{tidy(was['name'])}”.")
        except OriginalsBad as exc:
            raise _End(str(exc)) from None
        _save(client, FOOD, was, _values(row["to"], row["toPlural"]))
        _after(config, lambda data: _drop(data, row["id"]))
        _not_done(config.data_dir, row["id"])
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Put back the original names of", "They have the name again that they had before Companion.", done, left + left_before, end)


def _after(config: Config, change: Callable[[dict], None]) -> None:
    """Mealie is changed already, so a full disk is told as that."""
    try:
        _change(config.data_dir, change)
    except (Busy, OSError) as exc:
        log.error("Names of foods: %s", exc)
        raise _End(NO_FILE, saved=True) from None


def keep(config: Config, client: MealieClient, food_id: str, stays: bool) -> dict:
    """"Not this one", or offer it again. Mealie is only read."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    if not stays:
        _change(config.data_dir, lambda data: data["keep"].clear() if food_id == "all" else data["keep"].pop(food_id, None))
        return {"text": "They are offered again." if food_id == "all" else "It is offered again.", "lines": [], "bad": False}
    food = next((f for f in _sound(client.list_foods()) if f["id"] == food_id), None)
    if food is None:
        raise CantDo("That food is not in Mealie any more.")
    _change(config.data_dir, lambda data: data["keep"].update({food_id: food["name"]}))
    return {"text": f"“{tidy(food['name'])}” stays as it is.", "lines": [], "bad": False}


# --- by itself -------------------------------------------------------------------------------------------------------


def by_itself(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime], blocked: Callable[[], str], backup: Callable[[], str]) -> str:
    """RENAME_FOODS, for the service. ``backup``: why there is no backup of Mealie that opens. Returns why it could not do (all of) it, which the page
    shows too. Raises HttpError or OSError."""
    data = load(config.data_dir)
    rows, text = _to_do(client.list_foods(), config.food_names, data, originals(config.data_dir) or {}), ""
    if rows:
        some = ", ".join(f"{tidy(r['name'])} → {tidy(r['to'])}" for r in rows[:SHOWN]) + (f" and {len(rows) - SHOWN} more" if len(rows) > SHOWN else "")
        if why := blocked():
            text = f"{why} Companion would rename {len(rows)} food{'s' if len(rows) != 1 else ''}: {some}."
        elif len(rows) > BIG and (why := backup()):
            text = f"{len(rows)} foods wait for a new name. Companion first needs a backup of Mealie that opens. {why}"
        else:
            result = rename(config, client, job, rows, now, blocked)
            text = " ".join([result["text"], *result["lines"]]) if result["bad"] or result["lines"] else ""
            log.info("Names of foods: %s", " ".join([result["text"], *result["lines"]]))
    if text != load(config.data_dir)["auto"].get("text", ""):
        if text:
            log.info("Names of foods: %s", text)
        _change(config.data_dir, lambda data: data.update(auto={"at": iso(now()), "text": text} if text else {}))
    return text
