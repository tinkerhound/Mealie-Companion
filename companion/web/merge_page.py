"""The page Foods that may be the same: what ``merge.py`` found, for the template. Mealie is not asked here."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .. import merge
from ..same_names import FOOD, UNIT, aliases, size, tidy
from ..store import Renames

JOB = "same-foods"
LOOK, MERGE = "look", "merge"  # what the job is doing
TITLES = {FOOD: "Foods", UNIT: "Units"}
SHOWN_NAMES = 10


def _item(data: dict, item: dict) -> dict[str, Any]:
    facts = [", ".join(aliases(item)) and f"also called {', '.join(map(tidy, aliases(item)))}", (item.get("label") or {}).get("name") and f"label {item['label']['name']}",
             size(item) and f"standard size {size(item)[0]:g} {size(item)[1]}"]
    return {"id": item["id"], "name": tidy(item["name"]) or "?", "count": len(data["uses"].get(item["id"], [])), "facts": ", ".join(x for x in facts if x)}


def build(data_dir: Path, *, shown: int, at: Callable[[str], str]) -> dict[str, Any]:
    """The last look (``at`` "" if there is none), the pairs that are hidden, and the merge that has to be looked at. ``damaged``: nobody knows
    which pairs are hidden, so none is shown."""
    damaged = merge.hidden_damaged(data_dir)
    data, off, waiting = merge.load(data_dir), [] if damaged else merge.hidden(data_dir), merge.open_record(data_dir)
    view: dict[str, Any] = {"at": "", "groups": [], "left": 0, "count": 0, "unread": 0, "total": 0, "open": None, "damaged": damaged,
                            "hidden": [{"a": p["a"], "b": p["b"], "names": " and ".join(f"“{tidy(n)}”" for n in p["names"])} for p in off]}
    if waiting:
        record = waiting[1]
        view["open"] = {"names": f"{merge.quoted(record['gone'])} into {merge.quoted(record['kept'])}", "unclear": record["status"] != merge.PROBLEM,
                        "problems": record["problems"][:20]}
    if data is None:
        return view
    found = [] if damaged else merge.groups(data_dir, data)
    when, unread = at(data["at"]), data["unread"]
    out = []
    for g in found[:shown]:
        items = {i["id"]: _item(data, i) for i in g["items"]}
        out.append({"kind": g["kind"], "title": TITLES[g["kind"]], "items": list(items.values()), "rows": [
            {"from": items[r["from"]], "to": items[r["to"]], "why": r["why"]} for r in g["rows"]]})
    return {**view, "at": when[:1].lower() + when[1:], "groups": out, "left": max(0, len(found) - shown), "total": len(found), "count": data["count"], "unread": len(unread),
            "unread_names": ", ".join(unread[:SHOWN_NAMES]) + (f" and {len(unread) - SHOWN_NAMES} more" if len(unread) > SHOWN_NAMES else "")}


def question(data_dir: Path, kind: str, from_id: str, to_id: str, link: Callable[[str], str]) -> dict[str, Any]:
    """Raises merge.MergeRefused."""
    ask, renamed = merge.question(data_dir, kind, from_id, to_id), Renames(data_dir).all()
    return {**ask, "recipes": [{"name": r["name"], "link": link(Renames.now_at(renamed, r["id"], r["slug"]))} for r in ask["recipes"]]}
