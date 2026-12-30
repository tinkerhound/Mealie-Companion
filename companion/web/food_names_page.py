"""The page Names of foods: the foods in Mealie whose name is not written as FOOD_NAMES says, and one yes to rename them. With RENAME_FOODS the
service does the same by itself (``by_itself``).

Only capitals of ``name`` and ``pluralName`` ever change (``food_case.styled``). Recipes point to a food by its id, so no recipe is written. Asking,
reading again, saving and comparing go as on the page Fill in the blanks. Two foods with the same name are never renamed into each other.

Two files in the data folder:

``food-originals.json``, how each food was called before Companion, saved before Mealie is changed and never cleaned up:
    {"foods": {food id: {"name", "plural", "at", "done": whether it has a name from Companion now}}, "again": when it was gone and made again, "lost": and nothing
        knew the original names any more}
Each style is made from that name and not from the present one, so that "OLIVE OIL" can become "Fage yogurt" again. A food that a person gave other
letters since starts anew. A damaged file stays where it is, and nothing is renamed then. A file that is gone is made again: "first" below has the
names of all foods that Companion renamed, and the others are called as they were.

``food-names.json``:
    {"renamed": [{"n", "at", "by", "items": [{"id", "name", "plural", "to", "toPlural", "done"}]}], the newest last: what Undo can take back. "done"
        is false from before Mealie is asked until the new name was seen there: such a row says nothing, see ``_settle``
     "first": {food id: {"name", "plural", "at"}}, the original names of the foods that have one from Companion, once more
     "keep": {food id: name}, "Not this one"; "auto": {"at", "text", "none": only when there is no backup of Mealie and none is coming: why}, why the service waits
     "refused": {food id: {"name", "to", "tries", "next"}}, what Mealie did not take, and from when the service tries again ("" = never)}
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .. import actor, server
from ..catalog import Catalog
from ..config import Config
from ..food_case import AS_WRITTEN, styled
from ..health import parse_time
from ..history import FOODS_RENAMED, ActivityLog, note_change
from ..httpclient import HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..people import SEE
from ..plain_words import CHOICES
from ..same_names import FOOD, tidy
from ..state import iso, write_lock
from ..store import Busy, check_rows, file_lock, read_checked, read_json, whole, write_json
from . import blanks_page
from .blanks_page import DIFFERENT, NO_FILE, TOLD, _each, _End, _has, _Left, _NotSaved, _read, _save, _sound
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB = "food-names"
FILE, ORIGINALS = "food-names.json", "food-originals.json"
RENAME, UNDO, RESTORE = "rename", "undo", "restore"  # what the job is doing
BARE = "rename-bare"  # the yes to go on without a backup of Mealie, for that one time
MAKING = "It is being made now."  # why there is no backup yet: then nobody has to go on without one
FIRST, MOST = 100, 300  # foods on the page; more would make the form of the question too big
BIG = 20  # by itself, more than this in one go only with a backup of Mealie
SHOWN = 5  # names in a message
TRY_AGAIN = (timedelta(minutes=30), timedelta(hours=3), timedelta(days=1))  # after an error of Mealie on one food; from the third time on once a day
OTHER_STYLE = "The way food names are written was changed in Settings in the meantime."
BAD_ORIGINALS = f"The saved original names ({ORIGINALS} in Companion's data folder) can't be read, so no food is renamed. The file stays as it is. Put back a good copy of it, or move it away: then Companion makes a new one, with the original names of the foods that it renamed."


BAD_NAMES = f"What Companion remembers about the names of foods ({FILE} in its data folder) can't be read, so no food is renamed: it could be one that you chose to keep as it is. The file stays as it is. Put back a good copy of it, or move it away: then “Not this one” and Undo start empty."


class FileBad(OSError):
    """One of the two files is there and can't be used. The text is for the page."""


class OriginalsBad(FileBad):
    def __init__(self):
        super().__init__(BAD_ORIGINALS)


# --- the files ---------------------------------------------------------------------------------------------------


def _check(data: dict) -> None:
    if not isinstance(data.get("last", 0), int) or not all(isinstance(x, str) for x in data["keep"].values()):
        raise ValueError("keep")
    if not isinstance(data.get("wait", []), list) or not all(isinstance(x, str) for x in data.get("wait", [])):
        raise ValueError("wait")
    if not all(isinstance(x["tries"], int) and all(isinstance(x[k], str) for k in ("name", "to", "next")) for x in data["refused"].values()) or not all(isinstance(x, str) for x in data["auto"].values()):
        raise ValueError("refused")
    if not all(isinstance(x[k], str) or k == "plural" and x[k] is None for x in data["first"].values() for k in ("name", "plural", "at")):
        raise ValueError("first")
    check_rows(data["renamed"])
    for x in data["renamed"]:
        check_rows(x["items"])
        if not isinstance(x["n"], int) or not isinstance(x["at"], str) or not all(isinstance(i["done"], bool) and _is_row({k: v for k, v in i.items() if k != "done"}) for i in x["items"]):
            raise ValueError("renamed")


def _is_row(row: dict) -> bool:
    return set(row) == {"id", "name", "plural", "to", "toPlural"} and all(isinstance(row[k], str) for k in ("id", "name", "to")) and all(
        row[k] is None or isinstance(row[k], str) for k in ("plural", "toPlural"))


def load(data_dir: Path) -> dict:
    """Raises OSError when it is there and can't be read."""
    path = Path(data_dir) / FILE
    there = path.exists()
    data = read_checked(path, _check, strict=True, aside=False)
    if data is None and there and path.exists():  # damaged: what a person chose to keep is in it
        raise FileBad(BAD_NAMES)
    return data or {"renamed": [], "first": {}, "keep": {}, "refused": {}, "auto": {}}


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


def _sure(data: dict, food_id: str, number: int) -> None:
    """The new name is in Mealie: this row counts now, and an older one of the same food does not any more."""
    for x in data["renamed"]:
        x["items"] = [{**i, "done": True} if i["id"] == food_id else i for i in x["items"] if i["id"] != food_id or x["n"] == number]
    data["refused"].pop(food_id, None)


def _settle(data: dict, foods: list[dict]) -> list[dict]:
    """What became of the rows that were only asked: Companion or the connection stopped before the answer. With the new name in Mealie it is done,
    else it was no rename: the row goes. Returns those."""
    there, gone = {f["id"]: f for f in _sound(foods)}, []
    for number, row in [(x["n"], i) for x in data["renamed"] for i in x["items"] if not i["done"]]:
        food = there.get(row["id"])
        if food and (food["name"], _plural(food)) == (row["to"], row["toPlural"]):
            _sure(data, row["id"], number)
        else:
            _drop_asked(data, row["id"])
            gone.append(row)
    return gone


def _drop_asked(data: dict, food_id: str) -> None:
    for x in data["renamed"]:
        x["items"] = [i for i in x["items"] if i["id"] != food_id or i["done"]]


def settle(config: Config, client: MealieClient) -> None:
    """The same, in the file. Raises HttpError or OSError."""
    if all(i["done"] for x in load(config.data_dir)["renamed"] for i in x["items"]) or server.confirm(config.data_dir, client):
        return
    with write_lock(config.data_dir, timeout=blanks_page.LOCK_WAIT):  # not while one is being saved
        foods, gone = client.list_foods(), []
        _change(config.data_dir, lambda data: gone.extend(_settle(data, foods)))
        there = {f["id"]: f for f in _sound(foods)}
        for row in gone:
            if row["id"] in there:
                _original_again(config.data_dir, there[row["id"]])


def originals(data_dir: Path) -> dict[str, dict] | None:
    """None: nothing was saved yet. When the file is gone: those that the other file knows. Raises OriginalsBad."""
    saved = _originals(data_dir)
    if saved is None and (first := load(data_dir)["first"]):
        return {k: {**x, "done": True} for k, x in first.items()}
    return saved and saved["foods"]


def _check_originals(saved: dict) -> None:
    if not all(isinstance(k, str) and isinstance(x["name"], str) and isinstance(x["at"], str) and isinstance(x["done"], bool)
               and (x["plural"] is None or isinstance(x["plural"], str)) for k, x in saved["foods"].items()):
        raise ValueError("foods")
    if not isinstance(saved.get("again", ""), str) or not isinstance(saved.get("lost", False), bool):
        raise ValueError("again")


def _originals(data_dir: Path) -> dict | None:
    try:
        saved = read_json(Path(data_dir) / ORIGINALS)
        _check_originals(saved)
        return saved
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        log.error("%s can't be used (%s)", ORIGINALS, type(exc).__name__)
        raise OriginalsBad() from None


def _remember(data_dir: Path, foods: list[dict], food: dict, at: str) -> None:
    """How ``food`` is called now is safely on disk after this. The first time, that of all ``foods`` too."""
    path = Path(data_dir) / ORIGINALS
    with file_lock(path, timeout=10):
        saved = _originals(data_dir)
        if new := saved is None:
            known = originals(data_dir) or {}
            before = known or ActivityLog(data_dir).recent(1, FOODS_RENAMED)  # only the history knows it when both files are gone
            saved = {"foods": {**{f["id"]: {"name": f["name"], "plural": _plural(f), "at": at, "done": False} for f in _sound(foods)}, **known},
                     **({"again": at, "lost": not known} if before else {})}
        was = saved["foods"].get(food["id"])
        if anew := was is None or not was["done"] or not _same(was["name"], food["name"]):  # the last: a person gave it another name, and it starts anew
            saved["foods"][food["id"]] = {"name": food["name"], "plural": _plural(food), "at": at, "done": True}
        elif _plural(food) and not (was["plural"] and _same(was["plural"], food["pluralName"])):  # a person gave it this plural since
            anew = True
            was["plural"] = _plural(food)
        if new or anew:
            write_json(path, saved)


def _original_again(data_dir: Path, food: dict, sure: bool = False) -> None:
    """If ``food`` has its original name (``sure``: it has), Companion's name for it is over."""
    was = (originals(data_dir) or {}).get(food["id"])
    if not was or not was["done"] or not sure and (was["name"], was["plural"]) != (food["name"], _plural(food)):
        return
    path = Path(data_dir) / ORIGINALS
    with file_lock(path, timeout=10):
        if saved := _originals(data_dir):
            saved["foods"][food["id"]]["done"] = False
            write_json(path, saved)
    _change(data_dir, lambda data: data["first"].pop(food["id"], None))


def as_csv(data_dir: Path) -> str:
    """The saved names, for a spreadsheet: a name that starts like a formula gets an apostrophe there."""
    out = io.StringIO()
    rows = csv.writer(out)
    rows.writerow(["name", "plural", "saved", "id"])
    for food_id, x in sorted((originals(data_dir) or {}).items(), key=lambda x: x[1]["name"].casefold()):
        rows.writerow([f"'{v}" if v[:1] in tuple("=+-@\t\r") else v for v in (x["name"], x["plural"] or "", x["at"], food_id)])
    return "\ufeff" + out.getvalue()


# --- in Companion's own backup file --------------------------------------------------------------------------------------


@dataclass
class FromBackup:
    """What the original names in a backup would do here. Nothing is changed yet."""
    new: dict[str, dict]  # those that are not here
    other: dict[str, tuple[dict, dict]]  # food id -> (what is here, what would come instead)
    here: dict[str, dict]
    more: dict  # "again" and "lost" of the backup
    every: bool  # the backup knows all foods that are here

    def after(self) -> dict[str, dict]:
        """With all of it."""
        return {**self.here, **self.new, **{k: x for k, (_, x) in self.other.items()}}


def for_backup(data_dir: Path) -> dict | None:
    """The original names, also when only the second file has them. Raises FileBad."""
    foods = originals(data_dir)
    return {**{k: v for k, v in (_originals(data_dir) or {}).items() if k in ("again", "lost")}, "foods": foods} if foods else None


def change_words(was: dict, x: dict) -> str:
    name = f"{tidy(was['name'])} → {tidy(x['name'])}"
    return name if was["name"] != x["name"] else f"{tidy(was['name'])} (more than one: {tidy(was['plural'] or 'none')} → {tidy(x['plural'] or 'none')})"


def from_backup(data_dir: Path, saved: dict) -> FromBackup:
    """Raises ValueError when ``saved`` is damaged, FileBad for the files here."""
    try:
        _check_originals(saved)
        if not all(k and x["name"].strip() and parse_time(x["at"]) for k, x in saved["foods"].items()):
            raise ValueError("foods")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("foods") from exc
    load(data_dir)
    here, new, other = originals(data_dir) or {}, {}, {}
    for food_id, x in saved["foods"].items():
        x, was = {k: x[k] for k in ("name", "plural", "at", "done")}, here.get(food_id)
        if was is None:
            new[food_id] = x
            continue
        x["plural"] = x["plural"] or was["plural"]
        # Another name, with other letters, that a person gave since: the one from the backup would be of no use.
        if (x["name"], x["plural"]) != (was["name"], was["plural"]) and (_same(x["name"], was["name"]) or parse_time(x["at"]) > parse_time(was["at"])):
            other[food_id] = was, {**x, "done": True}  # the food can have a name from Companion now, and only this says what it was
    return FromBackup(new, other, here, {k: saved[k] for k in ("again", "lost") if k in saved}, set(here) <= set(saved["foods"]))


def put_in(data_dir: Path, found: FromBackup, new: bool, other: bool) -> None:
    """Only what the page showed: a name that was saved here since stays. Mealie is not changed. Raises OSError or Busy, before anything is written."""
    path = Path(data_dir) / ORIGINALS
    with file_lock(path, timeout=10):
        saved, here = _originals(data_dir), originals(data_dir) or {}
        load(data_dir)
        put = {**({k: x for k, x in found.new.items() if k not in here} if new else {}),
               **({k: x for k, (was, x) in found.other.items() if here.get(k) == was} if other else {})}
        if not put:
            return
        rest = {k: v for k, v in (saved or {}).items() if k != "foods"} if here else found.more
        if other and found.every:
            rest = found.more  # the names from after the loss are replaced
        write_json(path, {**rest, "foods": {**here, **put}})
    _change(data_dir, lambda data: data["first"].update({k: {n: x[n] for n in ("name", "plural", "at")} for k, x in put.items() if x["done"]}))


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


def _target(food: dict, style: str, saved: dict[str, dict], own: str = "") -> dict:
    name, plural = _first_name(food, saved)
    return _row(food, styled(name, style, own), styled(plural, style, own) if plural else plural)


def _differs(row: dict) -> bool:
    return (row["name"], row["plural"]) != (row["to"], row["toPlural"])


def plan(foods: list[dict], style: str, saved: dict[str, dict], own: str = "") -> tuple[list[dict], list[dict]]:
    """(what to rename, what has a twin: another food with the new name, plural or alias, whatever its capitals). ``own``: MY_FOOD_NAMES."""
    if style == AS_WRITTEN:
        return [], []
    named: dict[str, dict[str, str]] = {}
    for f in foods:
        for name in Catalog.food_names(f):
            named.setdefault(tidy(name).casefold(), {})[f["id"]] = f.get("name") or "?"
    rows, twins = [], []
    for f in _sound(foods):
        row = _target(f, style, saved, own)
        if _differs(row):
            others = {i: n for name in (row["to"], row["toPlural"]) if name for i, n in named.get(tidy(name).casefold(), {}).items() if i != f["id"]}
            twins.append({**row, "others": sorted(others.values(), key=str.casefold)}) if others else rows.append(row)
    return sorted(rows, key=lambda r: r["name"].casefold()), sorted(twins, key=lambda r: r["name"].casefold())


def _to_do(foods: list[dict], style: str, data: dict, saved: dict[str, dict], now: str = "", own: str = "") -> list[dict]:
    """What the service renames by itself: not what a person keeps, or gave its old name again in Mealie, nor what Mealie did not take. ``now``: also
    not what it tries again later. ``data`` is settled."""
    given = {i["id"]: i for x in data["renamed"] for i in x["items"]}

    def waits(row: dict) -> bool:
        no = data["refused"].get(row["id"])
        return bool(no) and no["to"] == row["to"] and (not no["next"] or bool(now) and now < no["next"])
    return [r for r in plan(foods, style, saved, own)[0] if r["id"] not in data["keep"] and not waits(r)
            and not (r["id"] in given and (given[r["id"]]["to"], given[r["id"]]["name"]) == (r["to"], r["name"]))]


def _wait(count: int) -> str:
    return f"{count} food{'s wait' if count != 1 else ' waits'}"


def _needs_backup(data: dict, rows: list[dict]) -> bool:
    """Many at once, or some left from many: renaming those without a backup ended early, and the yes was for that one time."""
    return len(rows) > BIG or any(r["id"] in data.get("wait", ()) for r in rows)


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
    _settle(data, foods)
    file = _originals(config.data_dir)
    rows, twins = plan(foods, config.food_names, saved or {}, config.my_food_names)
    rows, there = [r for r in rows if r["id"] not in data["keep"]], {f["id"] for f in foods}
    # After a yes to go on without a backup the old reason is still there, until the service looks again.
    many = not data["auto"].get("none") or _needs_backup(data, _to_do(foods, config.food_names, data, saved or {}, own=config.my_food_names))
    given_up = [tidy(r["name"]) for r in rows if (no := data["refused"].get(r["id"])) and no["to"] == r["to"] and (not no["next"] or no["tries"] >= len(TRY_AGAIN))]
    return {"given_up": ", ".join(given_up[:MOST]) + (f" and {len(given_up) - MOST} more" if len(given_up) > MOST else ""), "again": at(file["again"]) if file and "again" in file else "", "lost": bool(file and file.get("lost")), "gone": not file and bool(saved), "first": len(data["first"]),
            "rows": [_shown(r) for r in rows[:shown]], "count": len(rows), "left": max(0, len(rows) - shown), "more": shown < MOST, "twins": [{**_shown(r), "others": ", ".join(map(tidy, r["others"]))} for r in twins],
            "keep": sorted(({"id": k, "name": tidy(n)} for k, n in data["keep"].items() if k in there), key=lambda x: x["name"].casefold()), "refused": {r["id"] for r in rows if (data["refused"].get(r["id"]) or {}).get("to") == r["to"]},
            "auto": data["auto"].get("text", "") if config.rename_foods and many else "", "bare": bool(config.rename_foods and many and data["auto"].get("none")), "saved": len(saved or {}), "back": len(_back(foods, saved or {})[0]),
            "renamed": [{**x, "at": at(x["at"]), "items": [_shown(i) for i in x["items"]]} for x in reversed(data["renamed"]) if x["items"]]}


def _shown(row: dict) -> dict:
    return {**{k: tidy(v) for k, v in row.items() if k in ("name", "plural", "to", "toPlural")}, "id": row["id"], "both": row["plural"] != row["toPlural"]}


def style_name(style: str) -> str:
    return CHOICES["FOOD_NAMES"][style][0]


def how_many(config: Config, client: MealieClient, style: str, own: str, saved: dict[str, dict] | None = None) -> tuple[int, int, int]:
    """(so many foods RENAME_FOODS would rename with this style, of so many, so many have a twin). ``saved``: with these original names. Raises HttpError, OSError."""
    foods, saved, data = client.list_foods(), originals(config.data_dir) or {} if saved is None else saved, load(config.data_dir)
    _settle(data, foods)
    return len(_to_do(foods, style, data, saved, own=own)), len(foods), len(plan(foods, style, saved, own)[1])


# --- the question, and doing it ------------------------------------------------------------------------------------


def question(client: MealieClient, config: Config, ids: list[str]) -> dict[str, Any]:
    """What was ticked, as Mealie has it now. Raises CantDo."""
    there = {r["id"]: r for r in plan(client.list_foods(), config.food_names, originals(config.data_dir) or {}, config.my_food_names)[0]}
    rows = [there[i] for i in dict.fromkeys(ids) if i in there]
    if not rows:
        raise CantDo("Nothing to rename. " + ("These foods are different now." if ids else "Tick at least one first."))
    gone = len(set(ids)) - len(rows)
    return {"do": RENAME, "count": len(rows), "rows": [_shown(r) for r in rows], "left": [f"{gone} that {'is' if gone == 1 else 'are'} different now."] if gone else [], "picks": json.dumps(rows, ensure_ascii=False)}


def rows_bare(client: MealieClient, config: Config, now: datetime, mark: str | None = None) -> list[dict]:
    """What the service would rename now if it had a backup of Mealie. ``mark``: what ``question_bare`` showed. Raises CantDo."""
    data = load(config.data_dir)
    if not config.rename_foods or not data["auto"].get("none"):
        raise CantDo("Nothing was changed. Companion does not wait for a backup of Mealie now.")
    foods = client.list_foods()
    _settle(data, foods)
    rows = _to_do(foods, config.food_names, data, originals(config.data_dir) or {}, iso(now), config.my_food_names)
    if not rows or not _needs_backup(data, rows):
        raise CantDo(f"Nothing was changed. {BIG} foods or fewer need no backup: Companion renames them by itself at its next check.")
    if mark is not None and _mark(rows) != mark:
        raise CantDo(DIFFERENT)
    return rows


def question_bare(client: MealieClient, config: Config, now: datetime) -> dict[str, Any]:
    """All that waits for a backup. Raises CantDo."""
    rows = rows_bare(client, config, now)
    return {"do": BARE, "count": len(rows), "rows": [_shown(r) for r in rows], "left": [], "picks": _mark(rows), "none": load(config.data_dir)["auto"].get("none", "")}


def question_back(client: MealieClient, config: Config) -> dict[str, Any]:
    """All original names. Raises CantDo."""
    rows, left = _back(client.list_foods(), originals(config.data_dir) or {})
    if not rows:
        raise CantDo("Nothing to put back: every food that Companion renamed has its original name, or was changed since.")
    return {"do": RESTORE, "count": len(rows), "rows": [_shown(r) for r in rows], "left": left[:TOLD] + ([f"And {len(left) - TOLD} more."] if len(left) > TOLD else []), "picks": _mark(rows)}


def _mark(rows: list[dict]) -> str:
    """All rows of the question, short: with thousands of foods they would make the form too big."""
    return hashlib.sha256(json.dumps(sorted(rows, key=lambda r: r["id"]), sort_keys=True).encode()).hexdigest()


def rows_back(client: MealieClient, config: Config, mark: str) -> tuple[list[dict], list[str]]:
    """What ``question_back`` showed, after the yes. Raises CantDo when it is not the same any more."""
    rows, left = _back(client.list_foods(), originals(config.data_dir) or {})
    if not rows or _mark(rows) != mark:
        raise CantDo(DIFFERENT)
    return rows, left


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


def rename(config: Config, client: MealieClient, job: Job, rows: list[dict], now: Callable[[], datetime], blocked: Callable[[], str], bare: bool = False) -> dict:
    """The job, after a yes to ``question`` or by the service itself. ``blocked``: why nothing may be changed now, asked again before each one.
    ``bare``: someone said yes to doing it without a backup of Mealie."""
    settle(config, client)
    data_dir, number, foods, style = config.data_dir, _last_number(load(config.data_dir)) + 1, client.list_foods(), config.food_names
    twins, who = {r["id"] for r in plan(foods, style, originals(data_dir) or {}, config.my_food_names)[1]}, actor.current().name

    def one(row: dict) -> None:
        was = _read(client, FOOD, row["id"])
        if (was["name"], _plural(was)) != (row["name"], row["plural"]):
            raise _Left(f"it is called “{tidy(was['name'])}” now." if was["name"] != row["name"] else "its plural is different now.")
        try:
            if _target(was, style, originals(data_dir) or {}, config.my_food_names) != row or not _differs(row):
                raise _Left("it would get another name now.")
            if row["id"] in twins:
                raise _Left("another food has that name already.")
            if row["id"] in load(data_dir)["keep"]:
                raise _Left("someone chose to keep it as it is.")
            _remember(data_dir, foods, was, iso(now()))  # before anything else is changed
            first = originals(data_dir)[row["id"]]
        except FileBad as exc:
            raise _End(str(exc)) from None

        def note(data: dict) -> None:  # before it is saved, so that Undo knows it whatever happens
            data["first"][row["id"]] = {k: first[k] for k in ("name", "plural", "at")}
            if not data["renamed"] or data["renamed"][-1]["n"] != number:
                data["renamed"].append({"n": number, "at": iso(now()), "by": who, "items": []})
            data["renamed"][-1]["items"].append({**row, "done": False})

        def refused(again: bool) -> str:
            """Mealie did not take it. Returns when the service tries again, for the page."""
            before = load(data_dir)["refused"].get(row["id"]) or {}
            tries = before["tries"] + 1 if before.get("to") == row["to"] else 1
            wait = TRY_AGAIN[min(tries, len(TRY_AGAIN)) - 1] if again else None

            def change(data: dict) -> None:
                _drop_asked(data, row["id"])
                data["refused"][row["id"]] = {"name": row["name"], "to": row["to"], "tries": tries, "next": iso(now() + wait) if wait else ""}
            _change(data_dir, change)
            _original_again(data_dir, _read(client, FOOD, row["id"]))  # Mealie can have a third name now
            return "Companion tries it again later, if it renames foods by itself." if wait else "Companion does not try this one again by itself."
        _change(data_dir, note)
        try:
            _save(client, FOOD, was, _values(row["to"], row["toPlural"]))
        except _Left as exc:
            raise _Left(f"{exc} {refused(False)}") from None
        except _NotSaved as exc:  # Mealie said yes and has another name, or has an error on this one: not again and again
            raise _Left(f"{exc} {refused(exc.failed)}") from None
        except _End as exc:
            if exc.saved:
                _after(config, lambda data: _sure(data, row["id"], number))
            raise
        _after(config, lambda data: _sure(data, row["id"], number))
    if bare:  # first: also when this stops in the middle, what is left waits for a backup again
        _change(data_dir, lambda data: data.update(wait=[r["id"] for r in rows]))
    done, left, end = _each(config, client, job, rows, blocked, one)
    if bare:
        got = {r["id"] for r in done}
        rest = [r["id"] for r in rows if r["id"] not in got]
        try:
            _change(data_dir, lambda data: data.update(wait=rest, auto={**data["auto"], "text": re.sub(r"^\d+ foods? waits?", _wait(len(rest)), data["auto"].get("text", ""))}))
        except (Busy, OSError) as exc:
            log.error("Names of foods: %s", exc)  # then all of them are still noted
        if rest and end:
            end += " The rest waits for a backup of Mealie again."
    return _told(config, job, "Renamed", f"{'Without a backup of Mealie, as chosen on the page. ' if bare else ''}Only capitals changed. {style_name(style)}. Undo is on the page Names of foods.", done, left, end)


def undo(config: Config, client: MealieClient, job: Job, number: int, only: str, blocked: Callable[[], str]) -> dict:
    """The job: the name of before that time again, for all or only one. Only where it still has what Companion gave it. It counts as "Not this
    one": else the service would rename it again at its next check."""
    settle(config, client)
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
        _original_again(config.data_dir, {**was, "name": row["to"], "pluralName": row["toPlural"]})
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Took back the names of", "They have the name of before, and Companion does not rename them again by itself.", done, left, end)


def restore(config: Config, client: MealieClient, job: Job, rows: list[dict], left_before: list[str], blocked: Callable[[], str]) -> dict:
    """The job, after a yes to ``question_back``: the foods that Companion renamed get the name again that they had before."""
    settle(config, client)

    def one(row: dict) -> None:
        was = _read(client, FOOD, row["id"])
        try:
            if _row(was, *_first_name(was, originals(config.data_dir) or {})) != row:
                raise _Left(f"it was changed in Mealie: “{tidy(was['name'])}”.")
        except FileBad as exc:
            raise _End(str(exc)) from None
        _save(client, FOOD, was, _values(row["to"], row["toPlural"]))
        _after(config, lambda data: _drop(data, row["id"]))
        _original_again(config.data_dir, was, sure=True)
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
    settle(config, client)
    data = load(config.data_dir)
    rows = _to_do(client.list_foods(), config.food_names, data, originals(config.data_dir) or {}, iso(now()), config.my_food_names)
    text = none = ""
    if rows:
        some = ", ".join(f"{tidy(r['name'])} → {tidy(r['to'])}" for r in rows[:SHOWN]) + (f" and {len(rows) - SHOWN} more" if len(rows) > SHOWN else "")
        if why := blocked():
            text = f"{why} Companion would rename {len(rows)} food{'s' if len(rows) != 1 else ''}: {some}."
        elif (needed := _needs_backup(data, rows)) and (why := backup()):
            text = f"{_wait(len(rows))} for a new name. Companion first needs a backup of Mealie that opens. {why}"
            none = "" if why == MAKING else why
        else:
            result = rename(config, client, job, rows, now, blocked)
            if needed and data.get("wait"):  # there is a backup now
                _change(config.data_dir, lambda data: data.update(wait=[]))
            text = " ".join([result["text"], *result["lines"]]) if result["bad"] or result["lines"] else ""
            log.info("Names of foods: %s", " ".join([result["text"], *result["lines"]]))
    before = load(config.data_dir)["auto"]
    if (text, none) != (before.get("text", ""), before.get("none", "")):
        if text:
            log.info("Names of foods: %s", text)
        _change(config.data_dir, lambda data: data.update(auto={"at": iso(now()), "text": text, **({"none": none} if none else {})} if text else {}))
    return text
