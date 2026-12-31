"""The page Food list: which foods Companion may make in Mealie (``known_foods.py``). Search both lists, add and block foods, what a word means that
was not found, a whole group into Mealie at once, and your own list as a file.

All but the last two only change ``food-list.json`` in Companion's data folder. A recipe is never touched here.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Callable

from .. import food_case, food_names, server
from ..catalog import Catalog, normalize
from ..config import Config
from ..food_words import NoAnswer, make_food
from ..history import FOODS_ADDED, note_change
from ..httpclient import AUTH, HttpError
from ..known_foods import Food, FoodListStore, KnownFoods, built_in, key_of, name_problem, read_text
from ..log import get_logger
from ..mealie import MealieClient
from ..people import SEE
from ..same_names import tidy
from .blanks_page import _each, _End, _Left, why_not as _why_not
from .jobs import Job
from .waiting_page import CantDo

log = get_logger("web")
JOB, NAMES_JOB = "food-list", "food-list-names"
FIRST = 40  # found foods on the page at first
MOST_OWN = 3000
MOST_BYTES = 200 * 1024
NOT_NOW = "Nothing was changed: the food list or Mealie's foods are different now from what you saw. Please look again."
HEAD = ("# Your own food list of Mealie Companion. One food per line: \"name\", or \"name = other name, other name\".\n"
        "# The other names mean exactly the same food. Blocked foods and learned words are not in this file.\n")


def why_not(config: Config | None) -> str:
    """Why no foods may be made now."""
    return _why_not(config and config.part("ingredients"))


def groups() -> list[str]:
    return list(dict.fromkeys(f.group for f in built_in()))


def _row(food: Food, known: KnownFoods, own: bool) -> dict:
    return {"name": food.name, "others": ", ".join(food.others), "group": food.group, "own": own, "blocked": known.is_blocked(food.name)}


def build(config: Config, *, q: str, group: str, edit: str, shown: int, at: Callable[[str], str], ideas: dict | None) -> dict:
    known = FoodListStore(config.data_dir).load()
    view: dict[str, Any] = {"broken": known.broken, "count": len(built_in()), "groups": [{"name": g, "count": sum(f.group == g for f in built_in())} for g in groups()],
                            "own": sorted((_row(f, known, True) for f in known.foods), key=lambda r: r["name"].casefold()),
                            "blocked": sorted(known.blocked, key=str.casefold), "edit": None, "ideas": None,
                            "words": sorted(({"key": k, "word": w["word"], "to": w["to"], "at": at(w["at"])} for k, w in known.words.items()), key=lambda w: w["word"].casefold())}
    mine = {key_of(n) for f in known.foods for n in f.names}
    if q:
        wanted = normalize(q)
        found = []
        for f, own in [(f, True) for f in known.foods] + [(f, False) for f in built_in() if not mine & {key_of(n) for n in f.names}]:
            if wanted and (hits := [n for n in map(normalize, f.names) if wanted in n]):
                found.append((min((n != wanted, not n.startswith(wanted)) for n in hits), _row(f, known, own)))  # the whole name first, then what starts with it
        rows = [r for _, r in sorted(found, key=lambda x: (x[0], x[1]["name"].casefold()))]
        view.update(known=known.find(q) is not None, q_blocked=known.is_blocked(q))
    else:
        rows = [_row(f, known, False) for f in built_in() if f.group == group] if group else []
    view.update(rows=rows[:shown] if q else rows, left=max(len(rows) - shown, 0) if q else 0)
    if edit and (food := next((f for f in known.foods if f.name == edit), None)):
        view["edit"] = {"name": food.name, "others": ", ".join(food.others)}
        if ideas and ideas["name"] == food.name:
            view["ideas"] = [n for n in ideas["names"] if known.find(n) is None]
    return view


# --- the own list ----------------------------------------------------------------------------------------


def _change(config: Config, change: Callable[[dict], None]) -> None:
    try:
        FoodListStore(config.data_dir).change(change)
    except OSError as exc:
        log.warning("Could not save the food list (%s)", exc)
        raise CantDo("Companion could not save this in its data folder. Nothing was changed.") from None


def _told(text: str, *lines: str) -> dict:
    return {"text": text, "lines": list(lines), "bad": False}


def _put(data: dict, foods: list[Food], instead: str = "") -> list[str]:
    """Adds them. A food of his own with one of the same names makes place. Returns the names of those."""
    keys = {key_of(n) for f in foods for n in f.names} | ({key_of(instead)} if instead else set())
    gone = [f for f in data["foods"] if keys & {key_of(n) for n in (f["name"], *f["others"])}]
    data["foods"] = [f for f in data["foods"] if f not in gone] + [{"name": f.name, "others": list(f.others)} for f in foods]
    if len(data["foods"]) > MOST_OWN:
        raise CantDo(f"Nothing was changed: your own list can have {MOST_OWN} foods at most.")
    return [f["name"] for f in gone]


def save_food(config: Config, name: str, others: list[str], instead: str = "") -> tuple[str, dict]:
    """(the name it got, what to tell). ``instead``: the food that was being changed. Another food of his own is never pushed out by this."""
    name, others = tidy(name), list(dict.fromkeys(x for o in others if (x := tidy(o))))
    if any("," in x or "=" in x for x in [name]):
        raise CantDo("Nothing was changed: one name at a time, without a comma or =.")
    foods, problems = read_text(f"{name} = {', '.join(others)}" if others else name)
    if not foods:
        raise CantDo(f"Nothing was changed: {problems[0].partition(': ')[2] if problems else 'type a name first.'}")
    food = foods[0]
    if why := _no_food(food):
        raise CantDo(f"Nothing was changed: {why}.")

    def change(data: dict) -> None:
        keys, old = {key_of(n) for n in food.names}, key_of(instead) if instead else ""
        for f in data["foods"]:
            names = {key_of(n) for n in (f["name"], *f["others"])}
            if keys & names and key_of(f["name"]) != old:
                raise CantDo(f"Nothing was changed: “{f['name']}” on your own list has one of these names already.")
        _put(data, [food], instead)
    _change(config, change)
    blocked = FoodListStore(config.data_dir).load().is_blocked(food.name)
    return food.name, _told(f"“{food.name}” is on your own list{', with ' + ', '.join(food.others) if food.others else ''}. Nothing was changed in Mealie.",
                            *(["It is blocked, so Companion still does not make it."] if blocked else []))


def _no_food(food: Food) -> str:
    """Why this can't be on his own list, or ""."""
    return next((f"“{x}” does not look like the name of a food: {why}" for x in food.names if not _known(x) and (why := food_names.why_not(x))), "")


def _known(name: str) -> bool:
    return any(key_of(name) == key_of(n) for f in built_in() for n in f.names)


def remove_food(config: Config, name: str) -> dict:
    def change(data: dict) -> None:
        rest = [f for f in data["foods"] if f["name"] != name]
        if len(rest) == len(data["foods"]):
            raise CantDo("That one is not on your list any more.")
        data["foods"] = rest
    _change(config, change)
    return _told(f"“{name}” is off your own list. The food stays in Mealie, if it is there.")


def block(config: Config, name: str, on: bool) -> dict:
    name = tidy(name)
    if why := name_problem(name):
        raise CantDo(f"Nothing was changed: {why}.")
    known = FoodListStore(config.data_dir).load()
    same = {key_of(n) for n in known.names(name)}

    def change(data: dict) -> None:
        data["blocked"] = [x for x in data["blocked"] if key_of(x) not in same] + [name] * on
    _change(config, change)
    return _told(f"Companion never makes “{name}” now, under any of its names. A food that is in Mealie already is still used." if on else f"“{name}” is not blocked any more.")


def change_word(config: Config, key: str, to: str, now: datetime) -> dict:
    to = tidy(to)
    if why := name_problem(to):
        raise CantDo(f"Nothing was changed: {why}.")
    if not FoodListStore(config.data_dir).load().find(to) and (why := food_names.why_not(to)):
        raise CantDo(f"Nothing was changed: “{to}” does not look like the name of a food: {why}.")

    def change(data: dict) -> None:
        if key not in data["words"]:
            raise CantDo("That word was forgotten in the meantime.")
        data["words"][key].update(to=to, at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    _change(config, change)
    return _told(f"Saved: it is {to} from now on. Recipes that were done keep what they have.")


def forget_word(config: Config, key: str) -> dict:
    gone: list[str] = []

    def change(data: dict) -> None:
        if key in data["words"]:
            gone.append(data["words"].pop(key)["word"])
    _change(config, change)
    if not gone:
        raise CantDo("That word was forgotten in the meantime.")
    return _told(f"Companion forgot “{gone[0]}”. It asks again when a recipe has it. Recipes that were done keep what they have.")


def start_again(config: Config) -> dict:
    """After damage: an empty own list. The damaged file stays beside it."""
    _change(config, lambda data: None)
    return _told("You have a new, empty list of your own.")


# --- as a file -------------------------------------------------------------------------------------------


def as_text(config: Config) -> str:
    known = FoodListStore(config.data_dir).load()
    if known.broken:
        raise CantDo("Your food list is damaged, so there is nothing to download.")
    return HEAD + "".join(f"{f.line}\n" for f in sorted(known.foods, key=lambda f: f.name.casefold()))


def look_at(config: Config, raw: bytes | str) -> dict:
    """What a file would do, before anything is saved."""
    if len(raw) > MOST_BYTES:
        raise CantDo("That file is too big for a food list.")
    try:
        text = raw if isinstance(raw, str) else raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CantDo("That is not a text file. A food list has one food on each line.") from None
    foods, problems = read_text(text, _no_food)
    if not foods:
        raise CantDo(f"There is no food in it that can be used. {problems[0] if problems else ''}".strip())
    data = {"foods": [{"name": f.name, "others": list(f.others)} for f in FoodListStore(config.data_dir).load().foods]}
    lines = "".join(f"{f.line}\n" for f in foods)
    return {"do": "import", "foods": [f.line for f in foods], "count": len(foods), "problems": problems, "gone": _put(data, foods), "text": lines, "seen": _mark([lines, _own(config)])}


def _own(config: Config) -> list[str]:
    return sorted(f.line for f in FoodListStore(config.data_dir).load().foods)


def save_file(config: Config, text: str, seen: str) -> dict:
    text = text.replace("\r\n", "\n")
    if seen != _mark([text, _own(config)]):
        raise CantDo("Nothing was changed: your list is different now from what you saw. Please choose the file again.")
    foods = read_text(text, _no_food)[0]
    _change(config, lambda data: _put(data, foods) and None)
    return _told(f"{len(foods)} {'food is' if len(foods) == 1 else 'foods are'} on your own list now. Nothing was changed in Mealie.")


# --- a group into Mealie ---------------------------------------------------------------------------------


def _mark(what: object) -> str:
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()[:16]


def _to_make(config: Config, client: MealieClient, group: str) -> tuple[list[str], int, int]:
    """(the names to make, how many Mealie has already, how many are blocked)."""
    known, catalog = FoodListStore(config.data_dir).load(), Catalog(client.list_foods(), [])
    if known.broken:
        raise CantDo("Your food list is damaged, so nobody knows what you blocked. Look at the note at the top first.")
    foods = known.foods if group == OWN else [f for f in built_in() if f.group == group]
    if not foods:
        raise CantDo("There are no foods in that group.")
    make, there, blocked = [], 0, 0
    for food in foods:
        if any(catalog.find_food_by_name(n) for n in {*food.names, *known.names(food.name)}):
            there += 1
        elif known.is_blocked(food.name):
            blocked += 1
        else:
            make.append(food_case.styled(food.name, config.food_names, config.my_food_names))
    return make, there, blocked


OWN = "own"  # as a group: his own list


def question(config: Config, client: MealieClient, group: str) -> dict:
    make, there, blocked = _to_make(config, client, group)
    if not make:
        raise CantDo("Mealie has all foods of this group already." if not blocked else "Mealie has all foods of this group already, except the ones you blocked.")
    return {"do": "add-group", "group": group, "title": "your own list" if group == OWN else group, "names": make, "count": len(make), "there": there, "blocked": blocked, "seen": _mark(make)}


def add_group(config: Config, client: MealieClient, job: Job, group: str, seen: str, now: Callable[[], datetime], blocked: Callable[[], str]) -> dict:
    """The job, after a yes. NEW_FOODS_PER_DAY is about what recipes bring in by themselves, so it does not count here."""
    make = _to_make(config, client, group)[0]
    if _mark(make) != seen:
        raise CantDo(NOT_NOW)

    def one(row: dict) -> None:
        try:
            make_food(client, config.data_dir, row["name"], {"id": "", "name": "", "slug": ""}, now())
        except NoAnswer:
            raise _End("Mealie does not let Companion's user make foods. Turn on “User can manage group data” for that user.") from None
        except HttpError as exc:
            if exc.kind != AUTH and exc.status and 400 <= exc.status < 500:  # such as: someone made it in the meantime
                raise _Left("Mealie did not take it.") from None
            raise
    done, left, end = _each(config, client, job, [{"name": n} for n in make], blocked, one)
    stopped, many = bool(job.about.get("stop")), lambda n: f"{n} food{'s' if n != 1 else ''}"
    if done:
        note_change(config.data_dir, FOODS_ADDED, [r["name"] for r in done], need=SEE, title=f"Added {many(len(done))} from the food list to Mealie")
    return {"text": f"{f'Added {many(len(done))} to Mealie.' if done else 'Nothing was changed.'} {end}".strip(), "lines": left[:10] + ([f"And {len(left) - 10} more."] if len(left) > 10 else []), "bad": bool(end) and not stopped}
