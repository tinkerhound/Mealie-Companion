"""Words in an ingredient line that are no food in Mealie: they wait for a person, and the rest of the recipe is done.

The line itself has its amount and unit already, with the word in its note. One answer finishes every line with that word, and the word is learned
(``known_foods.py``), so it is not asked again. Only those lines change, and what depends on them: their other measurement, their substitute, their
link to a step. The recipe is not parsed again and the AI is not asked anything about it.

``<data>/waiting/foods.json``:

    {"words": {"oerio": {"word": "oerio", "firstAt", "guesses": ["Oreo"], "by": "spelling" | "ai" | "list" | "",
                         "recipes": {recipe id: {"name", "slug", "dry", "lines": [{"ref", "text", "was": what the line says now, "with": what it gets
                                                 beside the food}]}}}},
     "asked": {"oerio": "Oreo"}}      what the AI said, "" for no idea: it is asked once for each word

"dry": the recipe itself was not written yet, so there is no line to finish. "list": the word is on the food list, so it is not a mistake.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

from . import ai, food_case, food_names, measure_again, measure_feature, spelling, step_links
from .catalog import Catalog, normalize
from .cleanup_feature import is_cleaned, suggestions_after_parse
from .config import Config
from .httpclient import FORBIDDEN, NOT_FOUND, HttpError
from .known_foods import Food, FoodListStore, KnownFoods, key_of, name_problem
from .lines import Decision
from .log import get_logger
from .mealie import MealieClient
from .new_foods import NewFoods
from .same_names import aliases, tidy
from .state import iso
from .store import Busy, SnapshotStore, file_lock, read_checked, utc_now, write_json
from .writer import WORDS as FEATURE, EditedMeanwhile, LeftAlone, VerifyError, WriteResult, _same_qty, apply_change, marker_value, refuse_left_alone, with_marker

log = get_logger("foods")
FILE = "foods.json"
MOST_WORDS, MOST_ASKED = 1000, 5000
SPELLING, BY_AI, ON_LIST = "spelling", "ai", "list"
LINES, STEPS, NOTES = "recipeIngredient", "recipeInstructions", "notes"
AT_ONCE = 3  # questions to the AI in one check

TASK = """A word in the ingredient list of a recipe is no food that a recipe app knows. It may be a typing mistake, or the word of another language or region.
Say in "food" which food the cook most likely means: its usual English name, singular, in at most four words, without an amount, a brand of your own or
an explanation. Look at the whole line. If you do not know, or if the word is right as it is, say "" in "food". Never guess at random."""
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["food"], "properties": {"food": {"type": "string"}}}
MORE_TASK = """You get the name of a food. List the other names under which the very same food is written in recipes: regional names (Canada, United States, United
Kingdom, Mexico), other spellings and the usual plural if it is irregular. Not a similar food, not a kind of it, not a brand. At most eight, best known first.
An empty list if there are none."""
MORE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["names"], "properties": {"names": {"type": "array", "items": {"type": "string"}}}}


class NoAnswer(Exception):
    """This answer can't be used. The text is for the person."""


def _check(data: dict) -> None:
    if not isinstance(data["asked"], dict):
        raise ValueError("asked")
    for w in data["words"].values():
        if not isinstance(w["word"], str) or not isinstance(w["firstAt"], str) or not all(isinstance(g, str) for g in w["guesses"]) or w["by"] not in ("", SPELLING, BY_AI, ON_LIST):
            raise ValueError("a word is damaged")
        for r in w["recipes"].values():
            if not isinstance(r["name"], str) or not isinstance(r["slug"], str) or not all(isinstance(x[k], y) for x in r["lines"] for k, y in (("text", str), ("was", dict), ("with", dict))):
                raise ValueError("a recipe of a word is damaged")


class FoodWords:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "waiting" / FILE

    def _load(self, strict: bool = False) -> dict:
        return read_checked(self.path, _check, strict=strict) or {"words": {}, "asked": {}}

    def all(self) -> dict[str, dict]:
        return self._load()["words"]

    def get(self, key: str) -> dict | None:
        return self.all().get(key)

    def asked(self) -> dict[str, str]:
        return self._load()["asked"]

    def change(self, change: Callable[[dict], None]) -> None:
        """A word that no recipe has any more goes. Nothing is written when nothing changed."""
        with file_lock(self.path):
            data = self._load(strict=True)
            was = copy.deepcopy(data)
            change(data)
            data["words"] = {k: w for k, w in list(data["words"].items())[-MOST_WORDS:] if w["recipes"]}
            data["asked"] = dict(list(data["asked"].items())[-MOST_ASKED:])
            if data != was:
                write_json(self.path, data)

    def drop(self, recipe_id: str, key: str | None = None) -> None:
        def off(data: dict) -> None:
            for k, w in data["words"].items():
                if key in (None, k):
                    w["recipes"].pop(recipe_id, None)
        if self.path.exists():
            self.change(off)

    def renamed(self, recipe_id: str, name: str, slug: str) -> None:
        def new(data: dict) -> None:
            for w in data["words"].values():
                if recipe_id in w["recipes"]:
                    w["recipes"][recipe_id].update(name=name, slug=slug)
        if self.path.exists():
            self.change(new)


# --- a new word ------------------------------------------------------------------------------------------


def _names(catalog: Catalog, known: KnownFoods) -> list[tuple[str, str]]:
    """(each name, the food it stands for) of Mealie and of the food list. One food has one name here, also when both have it."""
    out = [(n, f["name"]) for f in catalog.foods.values() for n in catalog.food_names(f)]
    for _, foods in known.lists:
        for food in foods:
            there = next((f for n in food.names if (f := catalog.find_food_by_name(n))), None)
            if there is None and known.is_blocked(food.name):
                continue
            means = there["name"] if there else food.name
            out += [(n, means) for n in food.names] + [(n.removesuffix(" cheese"), means) for n in food.names if n.endswith(" cheese")]
    return out


@lru_cache(maxsize=4)
def _words_in(foods: tuple[Food, ...]) -> frozenset[str]:
    words = {x for f in foods for n in f.names for x in normalize(n).split()}
    return frozenset(words | set(map(key_of, words)))


def _may_be_meant(word: str, name: str, real: frozenset[str]) -> bool:
    """A word that is in the name of a food is no typing mistake: "cloves" is in "whole cloves", so it is not chives, and "pork lion" is some pork.
    It may still be a part of the name, or only the spaces are different."""
    word, name = normalize(word), normalize(name)
    if word.replace(" ", "") == name.replace(" ", ""):
        return True
    right = {key_of(x) for x in word.split() if x in real or key_of(x) in real and not x.endswith(("oe", "ie"))}  # "tomatoe" is wrong
    return len(right) < len(set(word.split())) and right <= set(map(key_of, name.split()))


def guess(word: str, catalog: Catalog, known: KnownFoods) -> tuple[list[str], str]:
    """(the foods it may be a typing mistake for, by what): without the AI."""
    said = known.word(word)
    if said and said["to"]:  # answered before, and that food is not there
        return [said["to"]], SPELLING
    if known.find(word):
        return [], ON_LIST
    real = frozenset().union(*(_words_in(foods) for _, foods in known.lists))
    names = [(n, means) for n, means in _names(catalog, known) if _may_be_meant(word, n, real)]
    found = spelling.near(word, names) or spelling.near(key_of(word), names)  # "onoins" is "onoin" first
    return found, SPELLING if found else ""


def _was(line: dict) -> dict:
    return {"quantity": line.get("quantity"), "unit": (line.get("unit") or {}).get("id"), "note": line.get("note") or "", "original": line.get("originalText") or ""}


def remember(data_dir: Path, recipe: dict, decisions: list[Decision], lines: list[dict], catalog: Catalog, known: KnownFoods | None, *, dry_run: bool, now: datetime) -> None:
    """After a recipe was done (or, in a dry run, looked at). ``lines``: the ones it has now. Never a reason to call that a failure."""
    new: dict[str, list[dict]] = {}
    at = {x.get("referenceId"): x for x in lines}
    words = {}
    for d in decisions:
        ref = d.wait and d.wait["line"].get("referenceId")
        if not ref or ref not in at:
            continue
        key = key_of(d.wait["word"])
        words.setdefault(key, d.wait["word"])
        new.setdefault(key, []).append({"ref": ref, "text": d.text, "was": _was(at[ref]), "with": {
            "note": d.wait["line"]["note"], "originalText": d.wait["line"].get("originalText"),
            **({"substitutions": d.wait["line"]["substitutions"]} if "substitutions" in d.wait["line"] else {})}})
    looked = {recipe["recipeIngredient"][d.index].get("referenceId") for d in decisions}
    store = FoodWords(data_dir)
    if not new and not store.path.exists():
        return

    def put(data: dict) -> None:
        rid = recipe["id"]
        for w in data["words"].values():
            there = w["recipes"].get(rid)
            if there and (there["dry"] or not dry_run):  # what was really written stays when a dry run looks at it again
                there["lines"] = [x for x in there["lines"] if x.get("ref") not in looked and not there["dry"]]
                if not there["lines"]:
                    del w["recipes"][rid]
        for key, rows in new.items():
            w = data["words"].get(key)
            if w is None:
                guesses, by = guess(words[key], catalog, known)
                if not by and data["asked"].get(key):
                    guesses, by = [data["asked"][key]], BY_AI
                w = data["words"][key] = {"word": words[key], "firstAt": iso(now), "guesses": guesses, "by": by, "recipes": {}}
            there = w["recipes"].setdefault(rid, {"dry": dry_run, "lines": []})
            if there["dry"] == dry_run:
                there.update(name=recipe.get("name") or recipe["slug"], slug=recipe["slug"], lines=there["lines"] + rows)
    try:
        store.change(put)
    except (OSError, Busy, KeyError, TypeError, ValueError) as exc:
        log.warning("Could not note which foods of %r were not found (%s: %s)", recipe.get("name"), type(exc).__name__, exc)


# --- the AI, when the spelling says nothing --------------------------------------------------------------


def to_ask(data_dir: Path) -> list[tuple[str, dict]]:
    data = FoodWords(data_dir)._load()
    return [(k, w) for k, w in data["words"].items() if not w["by"] and k not in data["asked"]]


def ask(config: Config, key: str, word: dict) -> str:
    """Asks the AI once what this word means, and keeps the answer, also when it has no idea. Raises AiUnavailable: then it was not asked."""
    text = next((x["text"] for r in word["recipes"].values() for x in r["lines"]), word["word"])
    try:
        reply = ai.AiClient.from_config(config).ask(TASK, {"word": word["word"], "line": text}, SCHEMA, schema_name="food_meant", max_tokens=1024)
        said = usable(reply.data["food"], word["word"], FoodListStore(config.data_dir).load())
    except ai.AiBadReply as exc:
        log.info("The AI's answer about the word %r can't be used (%s)", word["word"], exc)
        said = ""

    def keep(data: dict) -> None:
        data["asked"][key] = said
        if said and key in data["words"] and not data["words"][key]["by"]:
            data["words"][key].update(guesses=[said], by=BY_AI)
    FoodWords(config.data_dir).change(keep)
    log.info("The AI was asked what the word %r means: %s", word["word"], said or "no idea")
    return said


def usable(said: object, word: str, known: KnownFoods) -> str:
    """What the AI said, as the name of a food, or "": the same rules as for a name in a recipe."""
    name = tidy(said) if isinstance(said, str) else ""
    if name_problem(name) or food_names.why_not(name) or len(name.split()) > 5 or key_of(name) == key_of(word) or known.is_blocked(name):
        return ""
    return name


def more_names(config: Config, name: str) -> list[str]:
    """Other names of this food by the AI, for a person to choose from. Raises AiError."""
    reply = ai.AiClient.from_config(config).ask(MORE_TASK, {"food": name}, MORE_SCHEMA, schema_name="other_names", max_tokens=1024)
    known, out = FoodListStore(config.data_dir).load(), {}
    for said in reply.data["names"]:
        other = usable(said, name, known)
        if other and known.find(other) is None:
            out.setdefault(key_of(other), other)
    return list(out.values())[:8]


# --- the answer ------------------------------------------------------------------------------------------


@dataclass
class Answered:
    word: str
    to: str = ""  # the food; "" = it stays text
    new: bool = False  # that food was (would be) made in Mealie
    written: list[str] = field(default_factory=list)  # names of the recipes
    changed: list[str] = field(default_factory=list)  # their line is not as Companion left it: nothing was written
    later: list[str] = field(default_factory=list)  # with why; these still wait
    alias: str = ""  # what came of the other name in Mealie
    learned: bool = False
    stopped: str = ""  # why it ended early, and how many recipes were left then
    left: int = 0


def keep_text(data_dir: Path, key: str, word: str, *, dry_run: bool, now: datetime) -> Answered:
    if not dry_run:
        FoodListStore(data_dir).change(lambda data: data["words"].update({key: {"word": word, "to": "", "at": iso(now)}}))
        FoodWords(data_dir).change(lambda data: data["words"].pop(key, None))
    return Answered(word)


def _bare_lines(store: SnapshotStore, recipe: dict) -> tuple[list[dict], Any]:
    """(its lines without the sizes that Companion put behind an amount, those sizes)."""
    ours = measure_feature.wrote(store, recipe)
    return [measure_feature._bare(x, measure_feature._done_by_us(recipe), ours) for x in recipe.get(LINES) or []], ours


def _can_write(client: MealieClient, store: SnapshotStore, waits: dict) -> bool:
    """One of the lines still is as it was left, so that an answer changes something."""
    for rid, there in waits["recipes"].items():
        if there["dry"]:
            return True
        try:
            recipe = client.get_recipe(rid)
            refuse_left_alone(client, recipe)
        except LeftAlone:
            continue
        except HttpError as exc:
            if exc.kind not in (FORBIDDEN, NOT_FOUND):
                raise
            continue
        lines = _bare_lines(store, recipe)[0]
        if any(_place(lines, x) is not None for x in there["lines"]):
            return True
    return False


def food_for(name: str, catalog: Catalog, known: KnownFoods, config: Config) -> tuple[dict | None, str]:
    """(the food in Mealie, "") under any name of the list, or (None, the name to make it with). Raises NoAnswer."""
    if known.broken:
        raise NoAnswer("Your food list is damaged, so Companion makes no foods. Look at the page Food list first")
    name = " ".join(name.split())
    if why := name_problem(name):
        raise NoAnswer(f"Nothing was changed: {why}")
    if food := next((f for n in (name, *known.names(name)) if (f := catalog.find_food_by_name(n))), None):
        return food, ""
    if known.is_blocked(name):
        raise NoAnswer(f"Nothing was changed: you blocked “{name}” on the food list")
    listed = known.find(name)
    if not listed and (junk := food_names.why_not(name)):
        raise NoAnswer(f"Nothing was changed: “{name}” does not look like the name of a food: {junk}")
    return None, food_case.styled(listed.name if listed else name, config.food_names, config.my_food_names)


def make_food(client: MealieClient, data_dir: Path, name: str, recipe: dict, now: datetime) -> dict:
    try:
        food = client.create_food(name)
    except HttpError as exc:
        if exc.kind == FORBIDDEN:
            raise NoAnswer(f"Nothing was changed: Mealie does not let Companion's user make the food “{name}”. Turn on “User can manage group data” for that user") from None
        raise
    log.info("Created food %r", food["name"])
    NewFoods(data_dir).add(food, recipe, now)
    return food


def answer(config: Config, client: MealieClient, key: str, waits: dict, name: str, *, alias: bool = False, now: Callable[[], datetime] = utc_now,
           step: Callable[[], None] = lambda: None, stopped: Callable[[], str] = str) -> Answered:
    """``name``: the food that a person says it is. The caller holds the write lock, and gives ``config.part("ingredients")``.
    The word is learned with the first line that is written. ``step``: called after each recipe; ``stopped``: asked before each one why not to go on.
    Raises NoAnswer, HttpError or VerifyError; what was done by then is noted, and the rest still waits."""
    data_dir, word = config.data_dir, waits["word"]
    lists, store = FoodListStore(data_dir), FoodWords(data_dir)
    known, catalog = lists.load(), Catalog(client.list_foods(), client.list_units())
    food, make = food_for(name, catalog, known, config)
    to = make or food["name"]
    out = Answered(word, to, bool(make))
    if config.dry_run:
        out.written = sorted((r["name"] for r in waits["recipes"].values()), key=str.casefold)
        out.alias = f"“{word}” would become another name of {to} in Mealie." if alias and key_of(word) != key_of(to) else ""
        return out
    if make and _can_write(client, SnapshotStore(data_dir), waits):
        rid, first = next(iter(waits["recipes"].items()))
        food = make_food(client, data_dir, make, {"id": rid, "name": first["name"], "slug": first["slug"]}, now())
        catalog.add_food(food)
        to = out.to = food["name"]
    elif make:
        out.new = False
    listed = bool(make) and known.find(to) is None  # so that it is on the list from now on

    def learn(data: dict) -> None:
        data["words"][key] = {"word": word, "to": to, "at": iso(now())}
        if listed:
            data["foods"].append({"name": to, "others": []})

    def learned() -> None:
        if not out.learned:
            lists.change(learn)
            out.learned = True
    todo = sorted(waits["recipes"].items(), key=lambda kv: kv[1]["name"].casefold())
    for n, (rid, there) in enumerate(todo):
        if why := stopped():
            out.stopped, out.left = why, len(todo) - n
            break
        if there["dry"]:  # it is done as a whole later on, and the word is known by then
            learned()
            store.drop(rid, key)
            step()
            continue
        said = {"word": word, "to": to, "key": key, "listed": listed, "waits": {**{k: waits[k] for k in ("word", "firstAt", "guesses", "by")}, "recipes": {rid: there}}}
        try:
            done = _write(config, client, SnapshotStore(data_dir), rid, there, word, food, catalog, {
                "createdFoods": [to] if make else [], "learned": [{"word": word, "to": to}], "answered": said}, now)
        except LeftAlone as exc:
            out.later.append(f"{there['name']}: {exc}")
            step()
            continue
        except EditedMeanwhile:
            out.later.append(f"{there['name']}: someone edited it in Mealie at the same moment")
            step()
            continue
        except VerifyError:  # it was written
            learned()
            raise
        except HttpError as exc:
            if exc.kind == FORBIDDEN:
                out.later.append(f"{there['name']}: Mealie did not let Companion change it")
                step()
                continue
            if exc.kind != NOT_FOUND:
                raise
            done = None  # deleted in Mealie
        if done:
            learned()
        store.drop(rid, key)
        step()
        if done is not None:
            (out.written if done else out.changed).append(there["name"])
    if alias and out.learned and key_of(word) != key_of(to):
        out.alias = _other_name(client, food["id"], word)
    return out


def _other_name(client: MealieClient, food_id: str, word: str) -> str:
    """Mealie replaces all of a food by what it is sent, so it is read once more right before (as in merge.py). The answer is for the person."""
    foods = Catalog(client.list_foods(), [])
    fresh, taken = foods.foods.get(food_id), foods.find_food_by_name(word)
    if fresh is None or taken is not None:
        return f"“{word}” is another name of {fresh['name']} in Mealie already." if fresh and taken["id"] == food_id else f"“{word}” was not saved as another name: Mealie has a food with that name."
    try:
        after = client.update_item("food", {**fresh, "aliases": [*(fresh.get("aliases") or []), {"name": word}]})
    except HttpError as exc:
        log.warning("Could not save %r as another name of %r (%s)", word, fresh["name"], exc)
        return f"“{word}” could not be saved as another name of {fresh['name']} in Mealie."
    if tidy(word) not in map(tidy, aliases(after)):
        return f"Mealie did not keep “{word}” as another name of {fresh['name']}."
    log.info("The food %r has another name in Mealie: %r", fresh["name"], word)
    return f"“{word}” is another name of {fresh['name']} in Mealie now."


def _place(lines: list[dict], wanted: dict) -> int | None:
    """Where the line stands now, if it says just what Companion left there. ``lines``: without the sizes that Companion put in."""
    def same(line: dict) -> bool:
        now, was = _was(line), wanted["was"]
        return not line.get("food") and not line.get("referencedRecipe") and _same_qty(now["quantity"], was["quantity"]) and all(now[k] == was[k] for k in ("unit", "note", "original"))
    own = [n for n, x in enumerate(lines) if x.get("referenceId") == wanted["ref"]]
    found = own if own else [n for n, x in enumerate(lines) if same(x)]  # an import or copy gave it another id
    return found[0] if len(found) == 1 and same(lines[found[0]]) else None


def _write(config: Config, client: MealieClient, store: SnapshotStore, rid: str, there: dict, word: str, food: dict | None, catalog: Catalog, note: dict,
           now: Callable[[], datetime]) -> bool:
    """Puts the food in the lines of one recipe. False: none of them is as it was left. ``food``: None when there was no line for it, so it was not made."""
    recipe = client.get_recipe(rid)
    refuse_left_alone(client, recipe)
    old = recipe.get(LINES) or []
    bare, ours = _bare_lines(store, recipe)
    at = [(n, x) for x in there["lines"] if (n := _place(bare, x)) is not None]
    if not at:
        return False
    if food is None:
        raise EditedMeanwhile(f"{recipe.get('name')!r} was changed back at the same moment")
    settings = measure_feature.MeasureSettings.of(config)
    measured = settings.on and measure_feature._done_by_us(recipe)
    lines, plain, pieces = copy.deepcopy(old), copy.deepcopy(old), [[] for _ in old]
    for n, x in at:
        new = {**copy.deepcopy(old[n]), "food": copy.deepcopy(food), "note": x["with"]["note"], "originalText": x["with"]["originalText"], "display": ""}
        if "substitutions" in new and not new["substitutions"]:
            new["substitutions"] = [s for s in x["with"].get("substitutions") or [] if s["substituteFoodId"] in catalog.foods and s["substituteFoodId"] != food["id"]]
        plain[n], had = new, [p for p in ours.lines.get(old[n].get("referenceId"), ()) if p in f" {old[n].get('note') or ''}"]
        if measured and settings.that_work.lines != "off":
            lines[n] = measure_feature._line(new, settings.that_work, False, None, catalog.units)
            pieces[n] = sorted(measure_feature._put_in(new["note"], lines[n]["note"], set()))
        else:  # not switched on now: what is there stays
            lines[n], pieces[n] = {**new, "note": (new["note"] + "".join(sorted(had))).strip()}, sorted(had)
    changes: dict[str, Any] = {LINES: lines, "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(f"{len(at)} answered", now()))}
    if measured and (settings.note or settings.bakers):  # the note under the recipe has the line in it
        notes = measure_again.plan({**recipe, LINES: plain}, replace(settings, lines="off", steps=False, times=False), measure_again.known(store, recipe)).changes.get(NOTES)
        if notes is not None:
            changes[NOTES] = notes
    if steps := _linked(config, recipe, lines, [n for n, _ in at], word):
        changes[STEPS] = steps
    result = apply_change(client, store, recipe, changes, feature=FEATURE, note={**note, "pieces": {LINES: pieces}}, now=now)
    suggestions_after_parse(config.data_dir, recipe, result.recipe, now=now)
    log.info("%r: %r is %r now (undo with: undo %s)", recipe.get("name"), word, food["name"], recipe["slug"])
    return True


def _linked(config: Config, recipe: dict, lines: list[dict], at: list[int], word: str) -> list[dict] | None:
    """The steps with a link to these lines, where new steps got links and only one step names the food. By the rules of ``step_links``; the AI is not asked."""
    steps = recipe.get(STEPS) or []
    if not config.cleanup_links or not is_cleaned(recipe) or not any(s.get("ingredientReferences") for s in steps):
        return None
    refs = [lines[n].get("referenceId") for n in at]
    said = [{"text": s.get("text") or "", "from": [n], "uses": list(range(1, len(refs) + 1))} for n, s in enumerate(steps, 1)]
    as_written = [{**x, "food": {**x["food"], "name": word, "pluralName": None, "aliases": []}} if n in at else x for n, x in enumerate(lines)]
    for named in (lines, as_written):  # the steps may have the same mistake
        found = step_links.find(steps, named, said, refs)
        if any(found):
            return [{**copy.deepcopy(s), "ingredientReferences": [*(s.get("ingredientReferences") or []), *({"referenceId": r} for r in more)]} if more else s
                    for s, more in zip(steps, found)]
    return None


# --- undo ------------------------------------------------------------------------------------------------


def _put_back(data: dict, words: dict[str, dict]) -> None:
    for key, w in copy.deepcopy(words).items():
        data["words"].setdefault(key, {**w, "recipes": {}})["recipes"].update(w["recipes"])


def parse_undone(store: SnapshotStore, result: WriteResult) -> None:
    """The lines are as they were before Companion read them, so nothing in them waits for an answer. Kept with the undo, for when that is taken back."""
    data_dir, recipe, gone = store.root.parent, result.recipe, {}
    try:
        lines = _bare_lines(store, recipe)[0]

        def off(data: dict) -> None:
            for key, w in data["words"].items():
                there = w["recipes"].get(recipe["id"])
                if there and not there["dry"] and (left := [x for x in there["lines"] if _place(lines, x) is None]):
                    gone[key] = {**w, "recipes": {recipe["id"]: {**there}}}
                    there["lines"] = [x for x in there["lines"] if x not in left]
                    if not there["lines"]:
                        del w["recipes"][recipe["id"]]
        words = FoodWords(data_dir)
        if words.path.exists():
            words.change(off)
        if gone:
            store.update(result.snapshot, foodWords=gone)
    except (OSError, Busy, KeyError, TypeError, ValueError) as exc:
        log.warning("Could not take the words of %r off the waiting list (%s: %s)", recipe.get("name"), type(exc).__name__, exc)


def wait_again(data_dir: Path, words: dict[str, dict]) -> None:
    """That undo was taken back."""
    try:
        FoodWords(data_dir).change(lambda data: _put_back(data, words))
    except (OSError, Busy, KeyError, TypeError, ValueError) as exc:
        log.warning("Could not put words back on the waiting list (%s: %s)", type(exc).__name__, exc)


def undone(data_dir: Path, snap: dict) -> str:
    """An answer was undone: the word is forgotten and waits again. Returns that in words, for the person."""
    said = snap.get("answered") or {}
    try:
        def forget(data: dict) -> None:
            if (data["words"].get(said["key"]) or {}).get("to") == said["to"]:
                del data["words"][said["key"]]
            if said["listed"]:
                data["foods"] = [f for f in data["foods"] if f["name"] != said["to"] or f["others"]]

        FoodListStore(data_dir).change(forget)
        FoodWords(data_dir).change(lambda data: _put_back(data, {said["key"]: said["waits"]}))
    except (OSError, Busy, KeyError, TypeError, ValueError, AttributeError) as exc:
        log.warning("Could not forget a learned word (%s: %s)", type(exc).__name__, exc)
        return ""
    return f"Companion forgot that “{said['word']}” is {said['to']}. The word waits for your answer again."


def redone(data_dir: Path, snap: dict) -> None:
    """The undo was taken back."""
    said = snap.get("answered") or {}
    try:
        def learn(data: dict) -> None:
            data["words"][said["key"]] = {"word": said["word"], "to": said["to"], "at": iso(utc_now())}
            if said["listed"] and all(f["name"] != said["to"] for f in data["foods"]):
                data["foods"].append({"name": said["to"], "others": []})
        FoodListStore(data_dir).change(learn)
        for rid in said["waits"]["recipes"]:
            FoodWords(data_dir).drop(rid, said["key"])
    except (OSError, Busy, KeyError, TypeError, ValueError) as exc:
        log.warning("Could not learn a word again (%s: %s)", type(exc).__name__, exc)


# --- the service ------------------------------------------------------------------------------------------


def after_answers(store: SnapshotStore, recipe_id: str, since: str | None, now: str) -> str | None:
    """``now``, when the recipe went from the version ``since`` to it only by answers (and undoing them). Then nothing else has to look at it again."""
    if not since or since == now:
        return None
    history = store.history(recipe_id)
    at, answers = since, set()  # the files of the answers, of their undos, and of taking those back
    for path, snap in history:
        if snap.get("feature") == FEATURE or snap.get("undoes") in answers:
            answers.add(path.name)
            if snap.get("updatedAtBefore") == at and snap.get("updatedAtAfter"):
                at = snap["updatedAtAfter"]
    return now if at == now else None
