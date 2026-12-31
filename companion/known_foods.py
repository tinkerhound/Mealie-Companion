"""The food list: which foods Companion may make in Mealie, by which names they go, and what the owner said about words that were not found.

``known_foods.txt`` comes with Companion and is replaced by each update. What the owner adds is in ``<data>/food-list.json``, which no update touches:

    {"foods":   [{"name": "saskatoon berry", "others": ["serviceberry"]}],     go before the list that comes with Companion
     "blocked": ["surimi"],                                                    never made
     "words":   {"oerio": {"word": "oerio", "to": "Oreo", "at": "..."}}}       learned; "to" is "" for a word that stays text

Only names are in it, never an id of Mealie. Pure logic and two files: no network.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

from .catalog import Catalog, normalize
from .store import damaged_copies, file_lock, read_checked, write_json

BUILT_IN = Path(__file__).with_name("known_foods.txt")
FILE = "food-list.json"
MOST = 5000  # foods of his own
MOST_LETTERS = 80
_ENDS = (("ie", "y"), ("ve", "f"), ("oe", "o"), ("che", "ch"), ("she", "sh"), ("xe", "x"), ("sse", "ss"), ("ze", "z"))
_NAME = re.compile(r"[^\W_](?:[^\n\r\t=,\[\]#]*[^\s=,\[\]#])?")


@dataclass(frozen=True)
class Food:
    name: str
    others: tuple[str, ...] = ()
    group: str = ""

    @property
    def names(self) -> list[str]:
        return [self.name, *self.others]

    @property
    def line(self) -> str:
        return f"{self.name} = {', '.join(self.others)}" if self.others else self.name


def key_of(name: str) -> str:
    """The same for "Oreo" and "oreos", "leaf" and "leaves". Only to compare: it need not be a word."""
    words = normalize(name).split()
    if not words:
        return ""
    last = words[-1][:-1] if len(words[-1]) > 2 and words[-1].endswith("s") and not words[-1].endswith("ss") else words[-1]
    end = next(((end, short) for end, short in _ENDS if last.endswith(end) and len(last) > len(end) + 1), ("", ""))
    return " ".join([*words[:-1], last.removesuffix(end[0]) + end[1]])


def name_problem(name: str) -> str:
    """Why this can't be the name of a food on the list, or ""."""
    if not name:
        return "there is no name"
    if len(name) > MOST_LETTERS:
        return f"“{name[:30]}…” is longer than {MOST_LETTERS} letters"
    if not name.isprintable() or not _NAME.fullmatch(name) or not normalize(name):
        return f"“{name}” can't be the name of a food"
    return ""


def read_text(text: str, no_food: Callable[[Food], str] = lambda food: "") -> tuple[list[Food], list[str]]:
    """(the foods, what is wrong with which line) of a list as in ``known_foods.txt``. ``no_food``: why this food can't be on it, or ""."""
    foods, problems, group, seen = [], [], "", {}
    for n, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if m := re.fullmatch(r"\[([^\[\]]+)\]", line):
            group = m[1].strip()
            continue
        name, sign, rest = (part.strip() for part in line.partition("="))
        others = [x.strip() for x in rest.split(",")] if sign else []
        wrong = next((why for x in [name, *others] if (why := name_problem(x))), "")
        keys = [key_of(x) for x in [name, *others]]
        if not wrong and (twice := next((x for x, k in zip([name, *others], keys) if k in seen), "")):
            wrong = f"“{twice}” is on line {seen[key_of(twice)]} already"
        if not wrong and len(set(keys)) < len(keys):
            wrong = "one name is there twice"
        wrong = wrong or no_food(Food(name, tuple(others)))
        if wrong:
            problems.append(f"Line {n}: {wrong}.")
            continue
        seen.update(dict.fromkeys(keys, n))
        foods.append(Food(name, tuple(others), group))
    return foods, problems


@lru_cache(maxsize=1)
def built_in() -> tuple[Food, ...]:
    return tuple(read_text(BUILT_IN.read_text(encoding="utf-8"))[0])


def _catalog(foods: Iterable[Food]) -> Catalog:
    """The list in the shape of Mealie's own, so that a name is looked for in the same way. The id is the number in the list."""
    return Catalog(({"id": str(n), "name": f.name, "aliases": [{"name": x} for x in f.others]} for n, f in enumerate(foods)), [])


@lru_cache(maxsize=1)
def _built_in_catalog() -> Catalog:
    return _catalog(built_in())


class KnownFoods:
    """Both lists, as they are now."""

    def __init__(self, foods: Iterable[Food] = (), blocked: Iterable[str] = (), words: dict[str, dict] | None = None, *, broken: bool = False):
        self.foods, self.blocked, self.words, self.broken = tuple(foods), tuple(blocked), dict(words or {}), broken
        self._own = _catalog(self.foods)
        self._blocked = _catalog(Food(x) for x in self.blocked)
        self.learned = Catalog(({"id": k, "name": w["word"]} for k, w in self.words.items()), [])
        said = json.dumps([[f.line for f in self.foods], self.blocked, sorted((k, w["to"]) for k, w in self.words.items()), broken])
        self._sign = hashlib.sha256(said.encode()).hexdigest()[:12]

    def __repr__(self) -> str:  # part of what says that settings are the same (``ParseSettings``)
        return f"KnownFoods({self._sign})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, KnownFoods) and self._sign == other._sign

    __hash__ = None

    @property
    def lists(self) -> tuple[tuple[Catalog, tuple[Food, ...]], ...]:
        """His own first: that one wins."""
        return (self._own, self.foods), (_built_in_catalog(), built_in())

    def find(self, name: str) -> Food | None:
        for catalog, foods in self.lists:
            if hit := catalog.find_food_by_name(name):
                return foods[int(hit["id"])]
        return None

    def names(self, name: str) -> list[str]:
        """This name and, when it is on a list, all others of that food; the main one first."""
        food = self.find(name)
        return food.names if food else [name]

    def is_blocked(self, name: str) -> bool:
        return any(self._blocked.find_food_by_name(x) for x in self.names(name))

    def word(self, name: str) -> dict | None:
        """What the owner said about this word: {"word", "to", "at"}."""
        hit = self.learned.find_food_by_name(name)
        return self.words[hit["id"]] if hit else None


def _check(data: dict) -> None:
    if not all(isinstance(x["name"], str) and all(isinstance(o, str) for o in x["others"]) for x in data["foods"]) or not all(isinstance(x, str) for x in data["blocked"]):
        raise ValueError("food list")
    if not all(isinstance(w[k], str) for w in data["words"].values() for k in ("word", "to", "at")):
        raise ValueError("learned words")


class FoodListStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / FILE

    def load(self) -> KnownFoods:
        data = read_checked(self.path, _check)
        if data is None:  # with a damaged one nobody knows which foods must never be made
            return KnownFoods(broken=self.path.exists() or bool(damaged_copies(self.path)))
        return KnownFoods((Food(x["name"], tuple(x["others"])) for x in data["foods"]), data["blocked"], data["words"])

    def change(self, change: Callable[[dict], None]) -> KnownFoods:
        """Raises OSError or Busy when it can't be saved, and ValueError from ``change``: then nothing is."""
        with file_lock(self.path):
            data = read_checked(self.path, _check, strict=True) or {"foods": [], "blocked": [], "words": {}}
            change(data)
            _check(data)
            write_json(self.path, data)
        return self.load()
