"""The page Fill in the blanks: the standard value of units and the shop label of foods that have none in Mealie.

``blank_rules.py`` suggests, the AI suggests a label for the other foods when a person asks for that, and only what a person ticked and
said yes to is saved:

    build (the lists)  ->  question (what they ticked, read again)  ->  fill: each one is read again; still empty, and the same name?
        ->  written down here, for Undo  ->  saved  ->  read back and compared as a whole

Mealie has no "only if nobody changed it" and replaces the whole food or unit, so one moment stays open: a change that someone makes between
the last look at it and the save is lost. That is a few milliseconds for each one.

``<data>/blanks.json``:

    {"ai": {food id: {"name", "label": id of a label or "" for none, "of": the labels it chose from, see ``_mark``}},
     "filled": [{"n", "at", "by", "items": [{"kind", "id", "name", "shown", "set": {field: value}}]}]}, the newest last: what Undo can take back
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import actor, merge, server
from ..ai import AiBadReply, AiClient
from ..blank_rules import SIZES, blank_food, blank_unit, in_words, known_unit, label_for, shelves
from ..config import Config
from ..history import BLANKS, note_change
from ..httpclient import NOT_FOUND, HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..people import SEE
from ..same_names import FOOD, UNIT, aliases, tidy
from ..state import iso, write_lock, writes_stopped
from ..store import Busy, check_rows, file_lock, read_checked, whole, write_json
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB = "blanks"
FILE = "blanks.json"
FILL, UNDO, ASK = "fill", "undo", "ask"  # what the job is doing
FIRST, MOST = 100, 300  # foods on the page
BATCH = 40  # foods in one question to the AI
LOCK_WAIT = 30
TOLD = 20
FIELDS = {FOOD: ("labelId",), UNIT: ("standardQuantity", "standardUnit")}
WHAT = {FOOD: "shop label", UNIT: "standard value"}
DIFFERENT = "Nothing was changed: the list is different now from what you saw. Please look again."
NO_FILE = "Companion can't read or write its data folder. The log says why."
OTHER_MEALIE = "Companion was connected to another Mealie in the meantime."

TASK = """You sort the foods of a recipe app by the shelves of a shop, for a shopping list.
You get a numbered list of labels that the owner made, and a numbered list of foods. For each food give in "label" the number of the label where a
shopper finds that food, or 0 when none of them fits. Never bend a label to make it fit: 0 is a good answer.
Set "sure" to true only if there is no doubt. Answer once for every food."""


class _Left(Exception):
    """This one is not changed, the others go on."""


class _End(Exception):
    """Nothing after this one is changed. ``saved``: this one was."""

    def __init__(self, text: str, saved: bool = False):
        super().__init__(text)
        self.saved = saved


class _NotSaved(_End):
    """Mealie answered, and it is about this one only: it said yes and has something else, or it has an error of its own there
    (``failed``: that can pass)."""
    failed = False


# --- the file ----------------------------------------------------------------------------------------------------


def _check(data: dict) -> None:
    for x in data["ai"].values():
        if not all(isinstance(x[k], str) for k in ("name", "label", "called", "of")):
            raise ValueError("ai")
    if not isinstance(data.get("last", 0), int):
        raise ValueError("last")
    check_rows(data["filled"])
    for x in data["filled"]:
        check_rows(x["items"])
        if not isinstance(x["n"], int) or not isinstance(x["at"], str) or not all(
                i["kind"] in FIELDS and set(i["set"]) == set(FIELDS[i["kind"]]) and all(isinstance(i[k], str) for k in ("id", "name", "shown")) for i in x["items"]):
            raise ValueError("filled")


def load(data_dir: Path) -> dict:
    """Raises OSError when it is there and can't be read."""
    return read_checked(Path(data_dir) / FILE, _check, strict=True) or {"ai": {}, "filled": []}


def _change(data_dir: Path, change: Callable[[dict], None]) -> None:
    with file_lock(Path(data_dir) / FILE, timeout=10):
        data = load(data_dir)
        change(data)
        data["last"] = last_number(data)
        data["filled"] = [x for x in data["filled"] if x["items"]]
        write_json(Path(data_dir) / FILE, data)


def last_number(data: dict) -> int:
    """The highest number that was ever used: an old page must not take back what was filled in later."""
    return max([data.get("last") or 0, *(x["n"] for x in data["filled"])])


def _drop(data: dict, kind: str, item_id: str) -> None:
    for x in data["filled"]:
        x["items"] = [i for i in x["items"] if (i["kind"], i["id"]) != (kind, item_id)]


# --- what is empty, and what fits ------------------------------------------------------------------------------------


def _sound(items: Iterable[dict]) -> list[dict]:
    """Without what can't be shown or kept."""
    return [i for i in items if isinstance(i["id"], str) and isinstance(i["name"], str) and tidy(i["name"]) and whole(i["name"])]


def _mark(labels: list[dict]) -> str:
    return hashlib.sha256(json.dumps(sorted((x["id"], x["name"]) for x in labels)).encode()).hexdigest()[:16]


def _suggested(foods: list[dict], labels: list[dict], ai: dict) -> tuple[list[tuple[dict, dict, bool]], list[dict], int]:
    """([(food, label, the AI chose it)], the foods without a suggestion, how many of those the AI was not asked about)."""
    by_shelf, by_id, mark = shelves(labels), {x["id"]: x for x in labels}, _mark(labels)
    found, rest, new = [], [], 0
    for food in foods:
        said = ai.get(food["id"]) or {}
        said = said if said.get("name") == food["name"] and (said["of"] == mark or (by_id.get(said["label"]) or {}).get("name") == said["called"]) else {}
        if label := label_for(food, by_shelf):
            found.append((food, label, False))
        elif said.get("label"):
            found.append((food, by_id[said["label"]], True))
        else:
            rest.append(food)
            new += not said
    return found, rest, new


def build(config: Config, client: MealieClient, *, shown: int, at: Callable[[str], str]) -> dict[str, Any]:
    """For the template. Mealie is only read. Raises HttpError, or OSError for the own file."""
    data = load(config.data_dir)
    units, sure, unclear, other = [u for u in _sound(client.list_units()) if blank_unit(u)], [], [], []
    for u in units:
        word, why = known_unit(u)
        if word:
            sure.append({"id": u["id"], "name": tidy(u["name"]), "value": in_words(word)})
        elif why:
            unclear.append({"name": tidy(u["name"]), "why": why})
        else:
            other.append(tidy(u["name"]))
    labels, foods = _sound(client.list_labels()), [f for f in _sound(client.list_foods()) if blank_food(f)]
    found, rest, new = _suggested(foods, labels, data["ai"])
    rows = [{"id": f["id"], "name": tidy(f["name"]), "label": label["id"], "ai": by_ai} for f, label, by_ai in found]
    rows += [{"id": f["id"], "name": tidy(f["name"]), "label": "", "ai": False} for f in rest]
    return {"units": sure, "unclear": unclear, "other": other, "labels": [{"id": x["id"], "name": tidy(x["name"])} for x in labels], "foods": rows[:shown],
            "count": len(rows), "left": max(0, len(rows) - shown), "more": shown < MOST, "new": new, "suggested": len(found),
            "filled": [{**x, "at": at(x["at"])} for x in reversed(data["filled"])]}


# --- the question, and doing it ------------------------------------------------------------------------------------


def question(client: MealieClient, config: Config, units: list[str], foods: list[str], chosen: dict[str, str]) -> dict[str, Any]:
    """What was ticked, as Mealie has it now. ``chosen``: food id -> the label in its select, also of those that are not ticked. Raises CantDo."""
    rows, left = [], []
    if units:
        there = {u["id"]: u for u in _sound(client.list_units()) if blank_unit(u)}
        for uid in dict.fromkeys(units):
            word = known_unit(there[uid])[0] if uid in there else ""
            if word:
                rows.append({"kind": UNIT, "id": uid, "name": there[uid]["name"], "value": word, "shown": in_words(word)})
            else:
                left.append(f"{tidy(there[uid]['name'])}: its names are different now." if uid in there else "One unit is not empty any more.")
    if foods or chosen:
        labels, there = _sound(client.list_labels()), {f["id"]: f for f in _sound(client.list_foods()) if blank_food(f)}
        names, before = {x["id"]: x["name"] for x in labels}, {f["id"]: label["id"] for f, label, _ in _suggested(list(there.values()), labels, load(config.data_dir)["ai"])[0]}
        for fid in dict.fromkeys(foods):
            if fid not in there:
                left.append("One food is not empty any more.")
            elif chosen.get(fid) not in names:
                left.append(f"{tidy(there[fid]['name'])}: no label was chosen.")
            else:
                rows.append({"kind": FOOD, "id": fid, "name": there[fid]["name"], "value": chosen[fid], "shown": names[chosen[fid]]})
        left += [f"{tidy(there[fid]['name'])}: you chose a label, but it is not ticked." for fid, label in chosen.items()
                 if fid in there and fid not in foods and label in names and label != before.get(fid)]
    if not rows:
        raise CantDo(" ".join(["Nothing to fill in.", *(left[:5] or ["Tick at least one first."])]))
    by_label: dict[str, list[str]] = {}
    for r in rows:
        if r["kind"] == FOOD:
            by_label.setdefault(tidy(r["shown"]), []).append(tidy(r["name"]))
    return {"count": len(rows), "units": [{"name": tidy(r["name"]), "value": r["shown"]} for r in rows if r["kind"] == UNIT], "labels": sorted(by_label.items(), key=lambda x: x[0].casefold()),
            "left": left[:TOLD] + ([f"And {len(left) - TOLD} more."] if len(left) > TOLD else []), "picks": json.dumps(rows, ensure_ascii=False)}


def picks(text: str) -> list[dict]:
    """The question comes back with what it showed. Raises CantDo."""
    try:
        rows = json.loads(text)
        check_rows(rows)
        if not rows or not all(set(r) == {"kind", "id", "name", "value", "shown"} and all(isinstance(v, str) for v in r.values()) and r["kind"] in FIELDS and whole(r) for r in rows):
            raise ValueError("picks")
    except (ValueError, TypeError, RecursionError):
        raise CantDo(DIFFERENT) from None
    return rows


def why_not(config: Config | None) -> str:
    """Why nothing may be changed now, apart from the food or unit itself."""
    if config is None or config.dry_run:
        return "The dry run is on, so nothing is changed in Mealie."
    if stopped := writes_stopped(config.data_dir):
        return f"Companion has stopped changing recipes ({stopped.get('reason')})."
    if merge.open_record(config.data_dir):  # it compares all foods and units with how they were
        return "A merge has to be looked at first, on the page Foods that may be the same."
    return server.question(config.data_dir)


def _value(item: dict, field: str) -> Any:
    value = item.get(field) or None
    return round(value, 6) if isinstance(value, float) else value


def _has(item: dict, values: dict) -> bool:
    return all(_value(item, k) == _value(values, k) for k in values)


def _others(item: dict, values: dict) -> dict:
    """All that may not change. Mealie makes the aliases new with each save, so of those only the names."""
    out = {k: v or None for k, v in item.items() if k not in (*values, "label", "aliases", "createdAt", "updatedAt", "householdsWithIngredientFood")}
    return {**out, "aliases": sorted(aliases(item)), "householdsWithIngredientFood": sorted(map(str, item.get("householdsWithIngredientFood") or []))}


def _read(client: MealieClient, kind: str, item_id: str) -> dict:
    try:
        return client.get_item(kind, item_id)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise _Left("not in Mealie any more.") from None
        raise


def _save(client: MealieClient, kind: str, was: dict, values: dict) -> None:
    """Save it with these values, read it back and compare all of it. Raises _Left when Mealie refused, else _End."""
    name, failed = tidy(was["name"]), None
    try:
        client.update_item(kind, {**was, **values})
    except HttpError as exc:
        failed = exc
        log.warning("No clear yes from Mealie to a change of the %s %r: %s", kind, name, exc)
    try:
        now = client.get_item(kind, was["id"])
    except HttpError as exc:
        raise _End(f"Mealie could not be read after “{name}” was saved ({exc.kind.replace('_', ' ')}), so look at that one in Mealie.", saved=failed is None) from None
    before, after = _others(was, values), _others(now, values)
    if other := [k for k in {**before, **after} if (before.get(k) or None) != (after.get(k) or None)]:
        raise _End(f"Something else about “{name}” is different after it was saved: {', '.join(sorted(other))}. Look at that one in Mealie.", saved=_has(now, values))
    if not _has(now, values):
        if failed and failed.status and 400 <= failed.status < 500 and failed.status not in (401, 403, 408, 429):
            raise _Left(f"Mealie refused it ({failed.status}).")
        ended = (_NotSaved if failed is None or (failed.status or 0) >= 500 else _End)(f"Mealie did not save “{name}”" + (f" ({failed.status or failed.kind.replace('_', ' ')})" if failed else "") + ".")
        ended.failed = failed is not None
        raise ended


def _each(config: Config, client: MealieClient, job: Job, rows: list[dict], blocked: Callable[[], str], one: Callable[[dict], None]) -> tuple[list[dict], list[str], str]:
    """(what was done, what was left and why, why it ended early)."""
    if why := blocked() or server.confirm(config.data_dir, client):
        raise CantDo(f"Nothing was changed. {why}")
    fresh, done, left = server.fresh_mark(config.data_dir), [], []
    job.total = len(rows)
    for row in rows:
        if job.about.get("stop"):
            return done, left, "Stopped, as you asked."
        try:
            with write_lock(config.data_dir, timeout=LOCK_WAIT):
                if why := blocked() or (OTHER_MEALIE if server.fresh_mark(config.data_dir) != fresh else ""):
                    return done, left, why
                one(row)
            done.append(row)
        except _Left as exc:
            left.append(f"{tidy(row['name'])}: {exc}")
        except _End as exc:
            return done + [row] * exc.saved, left, str(exc)
        except HttpError as exc:
            return done, left, f"Mealie could not be read ({exc.kind.replace('_', ' ')})."
        except Busy:
            return done, left, "Companion is busy with a recipe. Try again in a minute."
        except OSError as exc:
            log.error("Fill in the blanks: %s", exc)
            return done, left, NO_FILE
        job.done += 1
    return done, left, ""


def _counted(rows: list[dict]) -> str:
    """"the shop label of 12 foods and the standard value of 1 unit"."""
    counts = [(kind, sum(r["kind"] == kind for r in rows)) for kind in FIELDS]
    return " and ".join(f"the {WHAT[kind]} of {n} {kind}{'s' if n != 1 else ''}" for kind, n in counts if n)


def _told(config: Config, job: Job, title: str, first: str, done: list[dict], left: list[str], end: str, back: bool) -> dict:
    stopped = bool(job.about.get("stop"))
    if done or end and not stopped:
        lines = merge._names([f"{tidy(r['name'])}: {'was ' * back}{tidy(r['shown'])}" for r in done])
        lines[35:] = ["And more."] if len(lines) > 35 else []
        note_change(config.data_dir, BLANKS, [*([first] if done else []), *lines, *([end] if end else [])], need=SEE, title=f"{title} {_counted(done)}" if done else f"{title} nothing")
    text = f"{title} {_counted(done)}." if done else "Nothing was changed."
    more = [f"And {len(left) - TOLD} more."] if len(left) > TOLD else []
    return {"text": f"{text} {end}".strip(), "lines": ([f"{len(left)} left as {'it is' if len(left) == 1 else 'they are'}:"] if left else []) + left[:TOLD] + more, "bad": bool(end) and not stopped}


def fill(config: Config, client: MealieClient, job: Job, rows: list[dict], now: Callable[[], datetime], blocked: Callable[[], str]) -> dict:
    """The job, after a yes to ``question``. ``blocked``: why nothing may be changed now, asked again before each one."""
    data_dir, number = config.data_dir, last_number(load(config.data_dir)) + 1
    labels = {x["id"]: x["name"] for x in client.list_labels()} if any(r["kind"] == FOOD for r in rows) else {}
    who = actor.current().name

    def one(row: dict) -> None:
        kind, was = row["kind"], _read(client, row["kind"], row["id"])
        if was["name"] != row["name"]:
            raise _Left(f"it is called “{tidy(was['name'])}” now.")
        if not (blank_food if kind == FOOD else blank_unit)(was):
            raise _Left(f"someone gave it a {WHAT[kind]} already.")
        if kind == FOOD:
            if labels.get(row["value"]) != row["shown"]:
                raise _Left(f"the label “{tidy(row['shown'])}” was changed or deleted.")
            values: dict[str, Any] = {"labelId": row["value"]}
        else:
            if row["value"] not in SIZES or known_unit(was)[0] != row["value"] or in_words(row["value"]) != row["shown"]:
                raise _Left("its names are different now.")
            values = dict(zip(FIELDS[UNIT], SIZES[row["value"]]))

        def remember(data: dict) -> None:  # before it is saved, so that Undo knows it whatever happens
            _drop(data, kind, row["id"])
            if not data["filled"] or data["filled"][-1]["n"] != number:
                data["filled"].append({"n": number, "at": iso(now()), "by": who, "items": []})
            data["filled"][-1]["items"].append({"kind": kind, "id": row["id"], "name": tidy(row["name"]), "shown": tidy(row["shown"]), "set": values})
        _change(data_dir, remember)
        try:
            _save(client, kind, was, values)
        except _Left:
            _change(data_dir, lambda data: _drop(data, kind, row["id"]))
            raise
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Filled in", "They were empty before. Undo is on the page Fill in the blanks.", done, left, end, False)


def undo(config: Config, client: MealieClient, job: Job, number: int, only: str, blocked: Callable[[], str]) -> dict:
    """The job: make empty again what was filled in then, or only one of it (its id). Only where it still has what Companion gave it."""
    rows = [i for x in load(config.data_dir)["filled"] if x["n"] == number for i in x["items"] if not only or i["id"] == only]
    if not rows:
        raise CantDo("Nothing was changed: that was taken back already.")

    def one(row: dict) -> None:
        kind, forget = row["kind"], lambda data: _drop(data, row["kind"], row["id"])
        try:
            was = _read(client, kind, row["id"])
            if not _has(was, row["set"]):
                raise _Left(f"it does not have the {WHAT[kind]} any more that Companion gave it.")
        except _Left:
            _change(config.data_dir, forget)
            raise
        _save(client, kind, was, dict.fromkeys(FIELDS[kind]))
        try:
            _change(config.data_dir, forget)
        except (Busy, OSError) as exc:
            log.error("Fill in the blanks: %s", exc)
            raise _End(NO_FILE, saved=True) from None
    done, left, end = _each(config, client, job, rows, blocked, one)
    return _told(config, job, "Took back", "They are empty again, as before.", done, left, end, True)


# --- asking the AI --------------------------------------------------------------------------------------------------


def _schema(numbers: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["foods"], "properties": {"foods": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["food", "label", "sure"],
        "properties": {"food": {"type": "integer"}, "label": numbers, "sure": {"type": "boolean"}}}}}}


def ask(config: Config, ai: AiClient, client: MealieClient, job: Job) -> dict:
    """The job: a label for the foods that the rules don't know. It only suggests: Mealie is read, not changed. What was answered is kept,
    so after a pause of the AI, when it is called again, only the others are asked about."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, labels = server.fresh_mark(config.data_dir), _sound(client.list_labels())
    if not labels:
        raise CantDo("There are no labels in Mealie to choose from.")
    mark, foods = _mark(labels), [f for f in _sound(client.list_foods()) if blank_food(f)]
    known = load(config.data_dir)["ai"]
    _, rest, _ = _suggested(foods, labels, known)
    todo = [f for f in rest if (known.get(f["id"]) or {}).get("name") != f["name"] or known[f["id"]]["of"] != mark]
    kept = job.kept
    kept.setdefault("tried", set()), kept.setdefault("found", 0), kept.setdefault("unusable", 0)
    todo = [f for f in todo if f["id"] not in kept["tried"]]
    job.total, in_a_row, end = job.done + len(todo), 0, ""
    for start in range(0, len(todo), BATCH):
        if job.about.get("stop"):
            end = "Stopped, as you asked. "
            break
        batch = todo[start:start + BATCH]
        data = {"labels": [{"number": n, "name": tidy(x["name"])} for n, x in enumerate(labels, 1)], "foods": [{"number": n, "name": tidy(f["name"])} for n, f in enumerate(batch, 1)]}
        try:
            reply = ai.ask(TASK, data, _schema({"type": "integer", "enum": list(range(len(labels) + 1))}), schema_name="shop_labels",
                           max_tokens=1024 + 40 * len(batch), accept=_schema({"type": "integer"}))
            in_a_row = 0
        except AiBadReply as exc:
            log.warning("The AI gave no usable labels for %d foods: %s", len(batch), exc)
            in_a_row, kept["unusable"] = in_a_row + 1, kept["unusable"] + len(batch)
            if in_a_row > 1:
                raise
            kept["tried"].update(f["id"] for f in batch)
            job.done += len(batch)
            continue
        answers: dict[int, list[dict]] = {}
        for x in reply.data["foods"]:
            answers.setdefault(x["food"], []).append(x)
        said = {}
        for n, f in enumerate(batch, 1):
            one = answers.get(n, [])
            if len(one) != 1 or not 0 <= one[0]["label"] <= len(labels):  # no answer, two, or a label that is not there
                kept["unusable"] += 1
                continue
            label, called = (labels[one[0]["label"] - 1][k] for k in ("id", "name")) if one[0]["label"] and one[0]["sure"] else ("", "")
            said[f["id"]] = {"name": f["name"], "label": label, "called": called, "of": mark}
            kept["found"] += bool(label)
        with write_lock(config.data_dir, timeout=LOCK_WAIT):  # (a switch to another Mealie takes it too)
            if server.fresh_mark(config.data_dir) != fresh or server.question(config.data_dir):
                raise CantDo(OTHER_MEALIE)
            _change(config.data_dir, lambda data: data["ai"].update(said))
        kept["tried"].update(f["id"] for f in batch)
        job.done += len(batch)
    found, unusable = kept["found"], kept["unusable"]
    text = f"{end}The AI suggests a label for {found} food{'s' if found != 1 else ''}. Nothing was changed in Mealie."
    return {"text": text, "lines": [f"No usable answer for {unusable} food{'s' if unusable != 1 else ''}. You can ask again."] if unusable else [], "bad": False}
