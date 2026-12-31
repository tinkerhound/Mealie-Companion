"""Feature 2: recipe step clean-up (Phase 5, step 22).

The AI **suggests** clearer steps. Nothing changes in Mealie until a person runs ``apply``.

    suggest  ->  AI reply  ->  mechanical checks (cleanup_checks)  ->  saved suggestion
    show     ->  old and new steps side by side, additions, words not in the original
    apply    ->  recipe unchanged since?  ->  shared write path (snapshot, undo works)
    reject   ->  suggestion removed and remembered as rejected

Suggestions live in ``<data>/suggestions/<recipe id>.json`` with the ``updatedAt`` they were
based on. Rejected and failed ones are kept in ``<data>/suggestions/log/`` for the eval.
"""

from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from itertools import combinations
from pathlib import Path
from typing import Callable, Iterable

from . import choices, clear_steps, food_weights, nots, step_links, unsaid, until
from .ai import AiBadReply, AiClient
from .amounts import amount
from .cleanup_checks import ACCEPTED_SCHEMA, SUGGESTION_SCHEMA, CheckResult, _facts, _food_guesses, _words, check_suggestion, ingredient_names, single_changes
from .easy_words import _ALSO_NOUNS, _VERBS
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, SnapshotStore, check_rows, read_checked, utc_now, write_json
from .writer import WriteResult, apply_change, find_or_create_tag, marker_value, with_marker, with_tag

log = get_logger("cleanup")
FEATURE = "cleanup"
MAX_REPLY_TOKENS = 1500  # small local models often have a 4096-token context

TASK = """You improve the written steps of a cooking recipe. You get the recipe name, its
numbered ingredient lines and its numbered steps.

Rewrite the steps so they are clear, plain English, in a sensible order:
- Fix grammar and spelling. Use short sentences. Keep the cook's meaning.
- Put preparation where it is needed: something done "first" or needed by an earlier step
  moves earlier.
- Do not add new actions or techniques (no extra stirring, covering, resting, flipping and
  so on). The one exception: "Preheat the oven to ..." when the recipe already gives the
  oven temperature, never before a long wait (chilling, rising, overnight). Never invent an amount, temperature, time or ingredient. Never change
  one. Never claim a step makes food safe.
- Keep vague amounts as written ("a few handfuls of ice", "a pinch", "to taste", "about").
- Keep optional things optional ("you may need", "if desired", "optional").
- Keep every choice a step gives (foods, tools, ways to do it): "milk, cream or yogurt" keeps all three.
- Keep every ingredient the steps mention. Do not add ingredients that the steps do not use.
- Keep the same number of steps unless merging or splitting clearly helps.
- Never write an amount from the ingredient lines into a step that did not say it: "add the sugar"
  stays "add the sugar". Amounts that a step already has stay in it.
- For each new step, list in "from" the numbers of the original steps it comes from. Every
  original step number must appear at least once.
- For each new step, list in "uses" the numbers of the ingredients that go in at that step, each
  ingredient only at the step where it is first used. Use an empty list if there are none or you
  are not sure.
- List in "additions" every thing you added that the original did not say, including
  equipment, containers and describing words (for example "microwave-safe bowl",
  "finely"). Use an empty list only if you added nothing.
- If the steps are already clear and in order, return them unchanged."""


def _swap(text: str, *pairs: tuple[str, str]) -> str:
    for old, new in pairs:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


# What the AI is asked for each CLEANUP_LEVEL. "normal" is TASK as it always was.
TASKS = {
    "normal": TASK,
    "light": _swap(
        TASK,
        ("Rewrite the steps so they are clear, plain English, in a sensible order:",
         "Improve only the wording of each step, so it is clear, plain English:"),
        ("""- Put preparation where it is needed: something done "first" or needed by an earlier step
  moves earlier.
""", """- Change as little as you can. A sentence that is already clear stays exactly as it is.
"""),
        ("""so on). The one exception: "Preheat the oven to ..." when the recipe already gives the
  oven temperature, never before a long wait (chilling, rising, overnight). Never invent""", """so on). Never invent"""),
        ("- Keep the same number of steps unless merging or splitting clearly helps.",
         "- Give back exactly the same steps in the same order: never move, join or split one."),
        ("""it comes from. Every
  original step number must appear at least once.""", """it comes from: step 1
  comes from [1], step 2 from [2], and so on.""")),
    "thorough": _swap(
        TASK,
        ("- Keep the same number of steps unless merging or splitting clearly helps.",
         """- Make the steps easy to follow while cooking: split a long step that holds several things
  to do into separate steps, and join very short steps that belong together.""")),
}


class CleanupRefused(Exception):
    """Nothing to do, or the action is not allowed right now. Nothing changed."""


class Outdated(CleanupRefused):
    """The recipe changed after the suggestion was made."""


class SuggestionRejected(Exception):
    """The AI's suggestion failed the checks and was thrown away."""

    def __init__(self, message: str, problems: list[str], data: dict | None = None):
        self.problems = problems
        self.data = data or {}  # the suggestion as made, for the eval report and the log
        super().__init__(message)


class NoChange(CleanupRefused):
    """The AI gave back the same steps. Nothing to suggest."""


def is_cleaned(recipe: dict) -> bool:
    from .writer import MARKERS
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


# What Mealie's web import writes as the only step when a page gives it none.
_STAND_INS = ("could not detect instructions", "no instructions found")


def has_step(text: str) -> bool:
    """False for an empty step and for Mealie's stand-in: there is nothing to work on."""
    return " ".join(text.split()).strip(" .").casefold() not in ("", *_STAND_INS)


def only_stand_in(steps: list[dict]) -> bool:
    """True when Mealie's stand-in is all there is. False without any words: then nobody knows what was there. False with a
    name or section title on a step: someone wrote that."""
    if any(str(s.get(key) or "").strip() for s in steps or [] for key in ("title", "summary")):
        return False
    texts = [t for s in steps or [] if (t := str(s.get("text") or "")).strip()]
    return bool(texts) and not any(map(has_step, texts))


# --- what the AI sees --------------------------------------------------------------------


def ingredient_line(ing: dict, *, fractions: bool = False) -> str:
    """One ingredient line as a person would read it. ``fractions``: for the web page; the AI gets decimals."""
    if ing.get("title") and not (ing.get("food") or ing.get("note")):
        return f"[{ing['title']}]"
    if not fractions:
        ing = food_weights.unweighed(ing)
    display = (ing.get("display") or "").strip()
    if display:
        return display
    q = ing.get("quantity")
    parts = [amount(q, ing.get("unit")) if fractions else f"{q:g}" if isinstance(q, (int, float)) and q else "", (ing.get("unit") or {}).get("name") or "",
             (ing.get("food") or {}).get("name") or "", ing.get("note") or ""]
    return " ".join(p for p in parts if p).strip() or (ing.get("originalText") or "").strip()


def request_data(recipe: dict) -> dict:
    return {
        "name": recipe.get("name") or "",
        "ingredients": _numbered_lines(recipe.get("recipeIngredient") or []),
        "steps": [{"number": n, **({"title": s["title"]} if (s.get("title") or "").strip() else {}),
                   "text": s.get("text") or ""}
                  for n, s in enumerate(recipe.get("recipeInstructions") or [], 1)],
    }


def _is_heading(ing: dict) -> bool:
    return bool(ing.get("title")) and not (ing.get("food") or ing.get("note") or ing.get("referencedRecipe"))


def _numbered_lines(ingredients: list[dict]) -> list[dict]:
    """The number is the place in Mealie's list, so a section heading leaves a gap: it is no ingredient."""
    out: list[dict] = []
    for n, ing in enumerate(ingredients, 1):
        if ing.get("title"):
            out.append({"section": ing["title"]})
        if not _is_heading(ing) and (line := ingredient_line({**ing, "title": ""})):
            out.append({"number": n, "text": line})
    return out


# --- suggestions on disk ---------------------------------------------------------------


class SuggestionStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "suggestions"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    def get(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    def _read(self, p: Path) -> dict | None:
        def fits(data: dict) -> None:
            if data["recipeId"] != p.stem:
                raise ValueError("another recipe's id")
            for key in ("oldSteps", "newSteps"):
                check_rows(data.get(key, []))
            check_rows((data.get("reply", {})).get("steps", []))
            for key in ("warnings", "additions", "newWords"):
                if not isinstance(data.get(key) or [], list):
                    raise ValueError(f"{key} is not a list")
            for part in (p for change in data.get("changes") or [] for p in change):
                if not part["new"] or not all(isinstance(n, int) and n > 0 for n in part["new"] + part["old"]):
                    raise ValueError("changes are not step numbers")
            for part in data.get("linked") or []:
                if not all(isinstance(line["id"], str) and isinstance(line["text"], str) for line in part):
                    raise ValueError("linked is not a list of ingredients for each step")

        return read_checked(p, fits)

    def save(self, suggestion: dict) -> Path:
        p = self.path(suggestion["recipeId"])
        write_json(p, suggestion)
        return p

    def log(self, record: dict, kind: str, now: datetime) -> Path:
        p = self.root / "log" / f"{now.strftime('%Y%m%dT%H%M%S.%fZ')}-{record['recipeId']}-{kind}.json"
        write_json(p, {**record, "outcome": kind})
        return p

    def remove(self, recipe_id: str) -> None:
        self.path(recipe_id).unlink(missing_ok=True)

    def waiting(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [data for p in sorted(self.root.glob("*.json")) if (data := self._read(p))]

    def moved(self, recipe_id: str, old_updated_at: str, new_updated_at: str) -> None:
        """Companion changed only the recipe's tags or categories: a suggestion for its steps, or
        a rejection of one, made for the version before counts for the new one."""
        paths = [self.path(recipe_id)]
        if (self.root / "log").is_dir():
            paths += (self.root / "log").glob(f"*-{recipe_id}-rejected.json")
        for p in paths:
            data = self._read(p) if p.parent == self.root else read_checked(p, aside=False)
            if data and data.get("basedOnUpdatedAt") == old_updated_at:
                write_json(p, {**data, "basedOnUpdatedAt": new_updated_at})

    def was_rejected(self, recipe_id: str, updated_at: str) -> bool:
        """True if a person rejected a suggestion for this exact version of the recipe."""
        folder = self.root / "log"
        if not folder.is_dir():
            return False
        for p in folder.glob(f"*-{recipe_id}-rejected.json"):
            if (read_checked(p, aside=False) or {}).get("basedOnUpdatedAt") == updated_at:
                return True
        return False


# --- the actions -----------------------------------------------------------------------


@dataclass
class Suggestion:
    recipe: dict
    check: CheckResult
    data: dict = field(default_factory=dict)  # what is saved
    path: Path | None = None


def make_suggestion(ai: AiClient, recipe: dict, *, level: str = "normal", links: bool = True, keep_clear: bool = False,
                    now: Callable[[], datetime] = utc_now) -> Suggestion:
    """Ask the AI and check the answer. Raises SuggestionRejected, AiBadReply or AiUnavailable. ``keep_clear``: CLEANUP_KEEP_CLEAR."""
    steps = recipe.get("recipeInstructions") or []
    if not any(has_step(s.get("text") or "") for s in steps):
        raise CleanupRefused(f"{recipe.get('name')!r} has no steps to clean up")
    reply = ai.ask(TASKS[level], request_data(recipe), SUGGESTION_SCHEMA, schema_name="recipe_steps",
                   max_tokens=MAX_REPLY_TOKENS, accept=ACCEPTED_SCHEMA)
    for s in reply.data.get("steps") or []:  # an "or" the AI adds would say that the time alone is enough
        said = " ".join(steps[k - 1].get("text") or "" for k in s.get("from") or [] if isinstance(k, int) and 1 <= k <= len(steps))
        s["text"] = until.without_added_or(s.get("text") or "", said)
    lines = [i.get("referenceId") for i in recipe.get("recipeIngredient") or []] if links else []
    return _checked(recipe, reply.data, reply.model, level, now().isoformat(), lines, put_back=True, keep_clear=keep_clear)


def _oven_too_early(steps: list[dict], reply: dict) -> str:
    from .easy import oven_before_wait  # here: it imports this module
    wait = oven_before_wait([s.get("text") or "" for s in steps], [s.get("text") or "" for s in reply.get("steps") or []])
    return f"the oven would go on before a long wait, and the recipe does not do that: \"{wait[:100]}\"" if wait else ""


def _checked(recipe: dict, reply: dict, model: str, level: str, created_at: str, lines: list | None = None,
             kept: list[str] = (), put_back: bool = False, keep_clear: bool = False) -> Suggestion:
    """The suggestion for this version of the recipe. Raises SuggestionRejected or NoChange.

    ``lines``: the reference ids of the ingredients, as the AI numbered them. None: made before the AI was asked for
    links, so none are added and an amount copied into a step stays the warning it was. ``kept``: what was said before about old words that
    came back. ``put_back``: a step that lost a choice or fails a check gets its old words back; not for a suggestion that was shown already.
    ``keep_clear``: a step that was clear already keeps its words, and so does each choice, see clear_steps and choices.put_right.
    """
    steps, ingredients = recipe.get("recipeInstructions") or [], recipe.get("recipeIngredient") or []
    new_style = lines is not None
    check = check_suggestion(steps, ingredients, reply, level=level, amounts_stay=new_style)
    as_asked = (recipe, reply, model, level, created_at, lines)
    mended = _with_good_steps(steps, ingredients, reply, check, level) if put_back and new_style else None
    if mended:
        reply, check, notes = mended
        kept = [*kept, *notes]
    if put_back and keep_clear:
        reply, check = _with_clear_steps(steps, ingredients, reply, check, level)
    if check.added_amounts and len(check.problems) == sum(map(len, check.added_amounts.values())):
        for whole in (False, True):
            other, notes = _without_amounts(steps, ingredients, reply, check, whole=whole)
            again = check_suggestion(steps, ingredients, other, level=level, amounts_stay=True)
            if again.ok and not again.unchanged:  # else there is nothing left to suggest: say why
                reply, check, kept = other, again, [*kept, *notes]
                break
    if put_back and check.ok:
        if keep_clear:
            reply, check = _with_same_choices(steps, ingredients, reply, check, level)
        reply, check, notes = _with_choices(steps, ingredients, reply, check, level, keep_clear)
        kept = [*kept, *notes]
        if keep_clear:
            reply, check = _with_steps_of_choices(steps, ingredients, reply, check, level)
    if check.ok and (lost := _lost_choices(steps, reply, keep_clear)):
        if put_back and _only_loses(steps, reply, lost):
            raise NoChange(f"The AI's only change to {recipe.get('name')!r} loses a choice")
        check.warnings += [f"step {k + 1} under “Now” {_CHOICE_WARNING[why].format('”, “'.join(names))}" for k, (why, names) in lost.items()]
    if check.ok and (early := _oven_too_early(steps, reply)):
        check.problems.append(early)
    if mended and (not check.ok or _says_the_same(steps, reply)):
        return _checked(*as_asked, keep_clear=keep_clear)  # nothing good is left: refused, for what was wrong at first
    linked: list[list[dict]] = [[] for _ in check.steps]
    if new_style and check.ok:
        by_id = {i.get("referenceId"): i for i in ingredients}
        for step, there, refs in zip(check.steps, linked, step_links.find(steps, ingredients, reply["steps"], lines)):
            there += [{"id": ref, "text": ingredient_line({**by_id[ref], "title": ""}, fractions=True)} for ref in refs]
            step["ingredientReferences"] = [*(step.get("ingredientReferences") or []), *({"referenceId": ref} for ref in refs)]
    data = {
        "recipeId": recipe["id"],
        "slug": recipe["slug"],
        "name": recipe.get("name"),
        "basedOnUpdatedAt": recipe["updatedAt"],
        "createdAt": created_at,
        "model": model,
        "level": level,
        "oldSteps": [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""}
                     for s in steps],
        "reply": reply,
        "problems": check.problems,
        "newSteps": [_without_id(s) for s in check.steps],
        "additions": check.additions,
        "newWords": check.new_words,
        "warnings": check.warnings,
        "unsaid": unsaid.added(recipe, [s["text"] for s in check.steps], check.additions) if check.ok and _in_english(recipe) else [],
        # what can be left out by itself, see chosen_steps
        "changes": single_changes(steps, ingredients, reply["steps"], frozenset(n for n, x in enumerate(linked, 1) if x))
        if check.ok else [],
        # which ingredients each new step gets a link to, and the ids behind the numbers in "uses"
        **({"linked": linked, "lines": lines, "kept": list(kept)} if new_style else {}),
        **({"textOnly": True} if lines and not any(i.get("food") for i in ingredients) else {}),  # so there are no links
        **({"keepClear": True} if keep_clear else {}),
    }
    if not check.ok:
        raise SuggestionRejected(f"The AI's suggestion for {recipe.get('name')!r} failed the checks",
                                 check.problems, data)
    if check.unchanged:
        raise NoChange(f"The AI suggests no changes for {recipe.get('name')!r}: its steps already read well")
    return Suggestion(recipe, check, data)


def _in_english(recipe: dict) -> bool:
    from .easy import language  # it imports this file
    return language(recipe) == "en"


def _put_back(said: list[dict], left_out: dict[int, dict], original: list[dict]) -> list[tuple[int, dict]]:
    """The AI's steps with the old ones in the place of some: (number of the new step, or 0 for an old one; what it says).
    ``left_out``: number of a new step -> the part of a change it is in."""
    out: list[tuple[int, dict]] = []
    for n, step in enumerate(said, 1):
        part = left_out.get(n)
        if part is None:
            out.append((n, step))
        elif n == part["new"][0]:  # what was there comes in its place
            out += [(0, {"text": original[k - 1].get("text") or "", "from": [k]}) for k in part["old"]]
    return out


_AMOUNT_ADDED = "the AI had put in “{}”, and an amount in a step does not change with the servings."
_CHOICE_GONE = "the AI had left out “{}”, and that is one of the choices."
_CHOICE_JOINED = "the AI had made it “{}”, and that is a choice between them, not both."
_CHOICE_MADE = "the AI had made it “{}”, and the recipe says all of them, not a choice."
_CHOICE_WARNING = {_CHOICE_MADE: "says all of them in the recipe, and now it is a choice: “{}”", _CHOICE_GONE: "gives a choice that is gone: “{}”", _CHOICE_JOINED: "gives a choice, and now it says both: “{}”"}


def _lost_choices(steps: list[dict], reply: dict, keep_clear: bool = False) -> dict[int, tuple[str, list[str]]]:
    """Place of an old step -> what is wrong with its choice now, and the words of it. ``keep_clear``: also "2 hours or overnight" and "swap a for b"."""
    texts = [s.get("text") or "" for s in steps], [s.get("text") or "" for s in reply["steps"]], [s.get("from") or [] for s in reply["steps"]]
    gone, both, made = choices.lost(*texts), choices.joined(*texts), choices.made_a_choice(*texts)
    if keep_clear:
        gone = {**{k: some for k, some in choices.put_right(*texts)[1].items() if some and k not in both}, **gone}
    return {k: next((why, some[k]) for why, some in ((_CHOICE_GONE, gone), (_CHOICE_JOINED, both), (_CHOICE_MADE, made)) if k in some)
            for k in sorted(gone.keys() | both.keys() | made.keys())}


def _only_loses(steps: list[dict], reply: dict, lost: dict[int, tuple[str, list[str]]]) -> bool:
    """Is there nothing in the AI's answer but a choice that is gone? Then there is nothing to show."""
    gone = [x for why, names in lost.values() if why == _CHOICE_GONE for x in names]
    return (all(s["from"] == [n] for n, s in enumerate(reply["steps"], 1))
            and choices.only_change([s.get("text") or "" for s in steps], [s.get("text") or "" for s in reply["steps"]], gone))


def _with_choices(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, level: str, keep_clear: bool = False) -> tuple[dict, CheckResult, list[str]]:
    """The AI's answer with the old words in each step that lost a choice ("milk, cream or yogurt", now "milk or cream"), as far as
    that goes together with the rest and leaves something to suggest."""
    kept: list[str] = []
    lost = _lost_choices(steps, reply, keep_clear)
    for k in list(lost):
        for whole in (False, True) if k in lost else ():  # an earlier one can have brought it back
            at = next(n for n, s in enumerate(reply["steps"], 1) if k + 1 in s["from"])
            other, notes = _with_old_words(steps, ingredients, reply, {at: lost[k][1]}, lost[k][0], whole=whole)
            again, left = check_suggestion(steps, ingredients, other, level=level, amounts_stay=True), _lost_choices(steps, other, keep_clear)
            if again.ok and not again.unchanged and k not in left and left.keys() <= lost.keys() and not _oven_too_early(steps, other):
                reply, check, lost = other, again, left
                kept += notes
                break
    return reply, check, kept


def _fits(steps: list[dict], ingredients: list[dict], before: tuple[dict, CheckResult], reply: dict, level: str) -> CheckResult | None:
    """The checks for an answer in which some steps got old words back. None when it is not as good as ``before``: a new problem or
    warning, another choice that is gone, or something that the AI had only said in the words that went out."""
    old, was = before
    check = check_suggestion(steps, ingredients, reply, level=level, amounts_stay=True)
    if not set(check.problems) <= set(was.problems) or len(check.warnings) > len(was.warnings):
        return None
    if _lost_choices(steps, reply, True).keys() - _lost_choices(steps, old, True).keys() or _oven_too_early(steps, reply) and not _oven_too_early(steps, old):
        return None
    now, then, there = (_content(s.get("text") or "" for s in some) for some in (reply["steps"], old["steps"], steps))
    return None if there & then - now else check


def _content(texts: Iterable[str]) -> set[str]:
    """The words of some steps that say something, "stirring" as "stir"."""
    return {nots.root(w) for t in texts for w in _words(t) if w not in choices.FILLER and w != "then" and not w.endswith("ly")} - nots._SMALL


def _moved(said: list[dict], n: int, k: int, added: set[int]) -> bool:
    """Does new step ``n``, made of old step ``k``, stand behind other steps than before?"""
    before = [s["from"] for m, s in enumerate(said, 1) if m < n and m not in added]
    return {j for some in before for j in some} != set(range(1, k)) or k > 1 and k - 1 not in before[-1]


def _with_clear_steps(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, level: str) -> tuple[dict, CheckResult]:
    """The AI's answer with the old words, in the new place, for each step that was clear already. Not for one that was joined or split, one that
    points at a step that moved ("the remaining sugar"), or one that something moved into or out of."""
    if len(check.problems) != sum(map(len, check.added_amounts.values())):
        return reply, check  # refused anyway, maybe because it names a step that does not exist
    texts = [s.get("text") or "" for s in steps]
    whole = {tuple(s["from"]) for s in reply["steps"] if len(s["from"]) == 1 and s["text"].strip() == texts[s["from"][0] - 1].strip()}
    said = [{**s, "from": [k for k in s["from"] if (k,) not in whole] or s["from"]} if len(s["from"]) > 1 else s
            for s in reply["steps"]]  # the AI names a step that still stands there in full as well: then it is not joined
    added = {n for change in single_changes(steps, ingredients, said) for part in change if not part["old"] for n in part["new"]}  # "Preheat the oven to 350°F."
    made = {k: [n for n, s in enumerate(said, 1) if k in s["from"] and n not in added] for k in range(1, len(steps) + 1)}
    back = {n[0]: k for k, n in made.items() if len(n) == 1 and set(said[n[0] - 1]["from"]) == {k} and said[n[0] - 1]["text"].strip() != texts[k - 1].strip()
            and clear_steps.is_clear(texts[k - 1]) and not (clear_steps.points_back(texts[k - 1]) and _moved(said, n[0], k, added))}
    names = ingredient_names(ingredients) or _food_guesses(ingredients)
    foods = [*(names or sorted(_content(texts))), *(o for t in texts for o in choices.options(t))]  # without ingredients: each word counts
    old, now = ([_facts([t], foods) for t in some] for some in (texts, [s["text"] for s in said]))
    total = sum(old, Counter())

    def doubtful(back: dict[int, int]) -> set[int]:
        """The ones that would make something be said twice, or not any more: it went to another step."""
        after = sum((old[back[n] - 1] if n in back else facts for n, facts in enumerate(now, 1) if n not in added), Counter())
        return {n for n, k in back.items() if any(after[f] > total[f] for f in old[k - 1] - now[n - 1]) or any(after[f] < total[f] for f in now[n - 1] - old[k - 1])}

    while wrong := doubtful(back):
        back = {n: k for n, k in back.items() if n not in wrong}

    def put(back: dict[int, int]) -> dict:
        new = [{**s, "text": texts[back[n] - 1]} if n in back else reply["steps"][n - 1] for n, s in enumerate(said, 1)]
        return {**reply, "steps": new, "additions": _additions_left(reply.get("additions") or [], said, new, texts, back)}

    if back and (again := _fits(steps, ingredients, (reply, check), other := put(back), level)):
        return other, again
    some: dict[int, int] = {}
    for n, k in back.items():  # one of them does not fit: the others still can
        if not doubtful(try_ := {**some, n: k}) and (again := _fits(steps, ingredients, (reply, check), put(try_), level)):
            some, best = try_, again
    return (put(some), best) if some else (reply, check)


_ABOUT_ADDING = frozenset(nots.root(w) for w in "added add adding step word words wording clarified clarify clarifying specified specify mention mentioned text sentence said says which what new".split())


def _additions_left(additions: list[str], said: list[dict], new: list[dict], texts: list[str], back: dict[int, int]) -> list[str]:
    """What the AI says it added, without what was certainly only in the words that went out."""
    if {s["text"].strip() for s in new} <= {t.strip() for t in texts}:
        return []  # every step has the recipe's own words
    still = set().union(*(_content([s["text"]]) - _content(texts[k - 1] for k in s["from"]) for n, s in enumerate(new, 1) if n not in back))

    def went(item: str) -> bool:
        words = _content([item]) - _ABOUT_ADDING
        numbers = {int(x) for x in re.findall(r"\d+", item)}
        return not words & still and any(words & _content([said[n - 1]["text"]]) - _content([texts[k - 1]]) and words <= _content([said[n - 1]["text"], texts[k - 1]]) and numbers <= {n, k}
                                         for n, k in back.items())
    return [item for item in additions if not went(item)]


def _put_right(steps: list[dict], reply: dict) -> tuple[list[str], dict[int, list[str]]]:
    return choices.put_right([s.get("text") or "" for s in steps], [s["text"] for s in reply["steps"]], [s["from"] for s in reply["steps"]])


def _with_same_choices(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, level: str) -> tuple[dict, CheckResult]:
    """"Add the yogurt, milk or cream" gets the recipe's own "milk, cream or yogurt" back, and the rest stays as the AI wrote it."""
    for n, text in enumerate(_put_right(steps, reply)[0]):
        if text != reply["steps"][n]["text"]:
            other = {**reply, "steps": [{**s, "text": text} if m == n else s for m, s in enumerate(reply["steps"])]}
            if again := _fits(steps, ingredients, (reply, check), other, level):
                reply, check = other, again
    return reply, check


def _with_steps_of_choices(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, level: str) -> tuple[dict, CheckResult]:
    """The whole old step where its choice is still not there word for word. Nothing is gone, so nothing is said about it."""
    for k in _put_right(steps, reply)[1]:
        for whole in (False, True):
            if k not in _put_right(steps, reply)[1]:
                break  # an earlier one brought it back
            n = next(n for n, s in enumerate(reply["steps"], 1) if k + 1 in s["from"])
            if not whole and clear_steps.points_back(steps[k].get("text") or "") and _moved(reply["steps"], n, k + 1, set()):
                continue
            other, _ = _with_old_words(steps, ingredients, reply, {n: []}, "", whole=whole)
            if k not in _put_right(steps, other)[1] and not _twice(steps, ingredients, reply, other, k) and (again := _fits(steps, ingredients, (reply, check), other, level)):
                reply, check = other, again
    return reply, check


def _twice(steps: list[dict], ingredients: list[dict], reply: dict, other: dict, k: int) -> bool:
    """Would the old step ``k`` say a food or a part of its choice again that the AI gave to another step?"""
    foods = [*(ingredient_names(ingredients) or _food_guesses(ingredients)), *choices.options(steps[k].get("text") or "")]
    was, before, now = (sum((_facts([s.get("text") or ""], foods) for s in some), Counter()) for some in (steps, reply["steps"], other["steps"]))
    return any(f[0] in ("food", "amount") and n > max(was[f], before[f]) for f, n in now.items())


_ACTS = frozenset(nots.root(w) for w in (*_VERBS, *_ALSO_NOUNS, "sit", "dump")) - {nots.root(w) for w in (  # (the others are more often something else)
    "let continue finish use enjoy make separate butter cream flour oil salt core grill heat line measure pinch plate form layer").split()}
_NO_FOOD = frozenset("all both each every first get let now until you your".split())
_NO_ACT = re.compile(r"\bpreheated\b|\bturn(?:s|ing)?\s+(?=(?:\w+\s+)?(?:golden|brown)\b)", re.I)  # nothing to do in "the preheated oven", "until they turn golden"
MOST_TRIES, _MOST_READ = 40, 60_000  # how often the whole recipe is checked for one suggestion, and fewer times for a long one: this many letters
MOST_TOGETHER, _MOST_AT_ONCE = 16, 4  # changes that are tried together, and how many of them at once
_WHAT_WAS_WRONG = [(re.compile(pattern), words) for pattern, words in (
    (r"step \d+: amount added to the step text: (.+)", _AMOUNT_ADDED.rstrip(".")),
    (r"optional wording dropped", "the AI had left out that something is optional"),
    (r"(?:a|the) \"not\"", "the AI had left out a “not”, or put it with something else"),
    (r"an approximate amount", "the AI had made an “about” exact"),
    (r"(?:the )?temperatures? ", "the AI had lost, added or changed a temperature"),
    (r"(?:the )?times? ", "the AI had lost, added or changed a time"),
    (r"numbers not in the recipe: (.+)", "the AI had written a number that is not in the recipe ({})"),
    (r"heat ", "the AI had lost, added or changed how high the heat is"),
    (r"\"each\" or \"per\"", "the AI had left out “each” or “per” beside an amount"),
    (r"ingredient no longer mentioned: (.+)", "the AI had left out “{}”"),
    (r"detail lost: (.+)", "the AI had left out “{}”"),
    (r"optional wording moved: (.+) is about (.+) now", "the AI had put {} with another food ({})"),
    (r"sign of doneness changed: (.+) became (.+)", "the AI had made {} into {}"))]


_SMALL_DETAIL = re.compile(r"detail lost: |optional wording moved: |sign of doneness changed: ")


def _was_wrong(problems: list[str]) -> str:
    """What the page says about a step that failed the checks."""
    out = []
    for problem in problems:
        found = next(((m, words) for pattern, words in _WHAT_WAS_WRONG if (m := pattern.match(problem))), None)
        out.append(found[1].format(*found[0].groups()) if found else f"the AI's words did not pass a check ({problem})")
    return "; ".join(dict.fromkeys(out)) + "."


def _says_the_same(steps: list[dict], reply: dict) -> bool:
    """Is there no other word in it, and every step in its place? Then only commas and capitals are different."""
    was, now = ([re.findall(r"\w+", (s.get("text") or "").lower()) for s in some] for some in (steps, reply["steps"]))
    return was == now


def _with_good_steps(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, level: str) -> tuple[dict, CheckResult, list[str]] | None:
    """The AI's answer with the old words for as few steps as possible, when some of its steps fail the checks: all checks count again for
    the result. Fewest old steps first, then the earliest. None: nothing is wrong, only amounts were added (see _without_amounts), it can't be
    done, or more than half of the recipe's steps would have to come back (then the AI did not understand the recipe). When only small details
    are lost there is no such limit: the AI did understand it, and what stays of the suggestion passes every check."""
    said = reply.get("steps") or []

    def look(other: dict) -> tuple[CheckResult, list[str]]:
        c = check_suggestion(steps, ingredients, other, level=level, amounts_stay=True)
        early = _oven_too_early(steps, other) if c.ok else ""
        return c, [*c.problems, *([early] if early else [])]

    wrong = check.problems or [x for x in [_oven_too_early(steps, reply)] if x]
    if not wrong or len(check.problems) == sum(map(len, check.added_amounts.values())) and check.problems:
        return None
    sources = [s.get("from") or [] for s in said]
    if any(not isinstance(k, int) or not 1 <= k <= len(steps) for some in sources for k in some) or not all(sources) \
            or {k for some in sources for k in some} != set(range(1, len(steps) + 1)):
        return None  # it is not clear what belongs to what

    texts = [s.get("text") or "" for s in steps]
    names = ingredient_names(ingredients) or _food_guesses(ingredients)
    words = names or sorted(w for w in _content(texts) if len(w) > 2 and w not in _NO_FOOD)  # no ingredients: any word can be one
    foods = [*words, *(o for t in texts for o in choices.options(t))]
    old, new = ([_facts([t], foods) for t in some] for some in (texts, [s.get("text") or "" for s in said]))
    for facts in (*old, *new):
        del facts["do", "let"]  # "let it cool" is not something that went to another step
    # What can go back: a change as a whole, a part of it (see moved_between), or one step with its old words in the new place. Each: (its parts, only the words?)
    changes, units = single_changes(steps, ingredients, said), []
    for change in changes:
        units.append((change, False))
        if len(change) > 1:
            units += [([part], False) for part in change]
        for part in change:
            units += [([{"old": [k], "new": [n]}], True) for n in part["new"] for k in set(sources[n - 1]) if len(part["new"]) > 1 and len(set(sources[n - 1])) == 1
                      and sum(k in some for some in sources) == 1 and texts[k - 1].strip() != said[n - 1]["text"].strip()
                      and not (clear_steps.points_back(texts[k - 1]) and _moved(said, n, k, set()))]
    olds = [sorted(k for part in unit for k in part["old"]) for unit, _ in units]
    news = [{n for part in unit for n in part["new"]} for unit, _ in units]
    small = all(_SMALL_DETAIL.match(problem) for problem in wrong)

    def too_many(some: tuple[int, ...]) -> bool:
        back = {k for u in some for k in olds[u]}
        return 2 * len(back) > len(steps) and not small

    def moved_between(some: tuple[int, ...]) -> bool:
        """Would something be there twice or not at all, because it went from a step that comes back to one that stays, or the other way?"""
        back_old, back_new = {k for u in some for k in olds[u]}, set().union(*(news[u] for u in some))
        kinds = []
        for parts in ([part for u in some for part in units[u][0]], [part for change in changes for part in change]):
            skip = (set(), set()) if not kinds else (back_old, back_new)
            kinds.append([(sum((old[k - 1] for k in part["old"] if k not in skip[0]), Counter()), sum((new[n - 1] for n in part["new"] if n not in skip[1]), Counter()))
                          for part in parts])
        if any((had - has) & (now - was) or (has - had) & (was - now) for had, has in kinds[0] for was, now in kinds[1]):
            return True
        back = [(part, *differs(part, (set(), set()))) for u in some for part in units[u][0]]
        stay = [(part, *differs(part, (back_old, back_new))) for change in changes for part in change]
        return any(gone & more or extra & less or beside(one, other) and acts(extra, gone) * acts(more, less) < 0
                   for one, gone, extra in back for other, less, more in stay)

    def differs(part: dict, skip: tuple[set[int], set[int]]) -> tuple[set[str], set[str]]:
        """The words that the AI left out of it, and those it put in."""
        was, now = (_content(_NO_ACT.sub("", t) for n, t in enumerate(some, 1) if n in part[which] and n not in gone)
                    for some, which, gone in ((texts, "old", skip[0]), ([x.get("text") or "" for x in said], "new", skip[1])))
        return was - now, now - was

    def beside(one: dict, other: dict) -> bool:
        return any(abs(a - b) <= 1 for which in ("old", "new") for a in one[which] for b in other[which])

    def acts(more: set[str], less: set[str]) -> int:
        """How many more things there are to do. In other words it can still be the same: "drain it" and "tip it into a colander"."""
        return len(more & _ACTS) - len(less & _ACTS)

    def put(some: tuple[int, ...]) -> dict:
        there_now, left_out = list(said), {}
        for u in some:
            for part in units[u][0]:
                if units[u][1]:
                    there_now[part["new"][0] - 1] = {**said[part["new"][0] - 1], "text": texts[part["old"][0] - 1]}
                else:
                    left_out |= {n: part for n in part["new"]}
        return {**reply, "steps": [step for _, step in _put_back(there_now, left_out, steps)]}

    tries, most = 0, min(MOST_TRIES, max(6, _MOST_READ // max(1, sum(map(len, texts)))))
    there, then = _content(texts), _content(s.get("text") or "" for s in said)
    tried: dict[tuple[int, ...], tuple[dict, CheckResult, list[str]]] = {}

    def attempt(some: tuple[int, ...]) -> tuple[dict, CheckResult, list[str]]:
        nonlocal tries
        if some not in tried:
            tries += 1
            other = put(some)
            tried[some] = (other, *look(other))
        return tried[some]

    def good(some: tuple[int, ...]) -> bool:
        if too_many(some) or moved_between(some):
            return False
        other, again, problems = attempt(some)
        return not problems and not again.unchanged and not _says_the_same(steps, other) and not there & then - _content(s.get("text") or "" for s in other["steps"])

    def order(some: tuple[int, ...]) -> tuple:
        return sum(len(olds[u]) for u in some), sorted(k for u in some for k in olds[u]), len(some), some

    def alone(u: int) -> set[str]:
        """What is wrong with it when the other steps are left out. Quick, and nearly always enough to find the bad ones."""
        at = {k: n for n, k in enumerate(olds[u], 1)}
        some = [{**said[n - 1], "from": [at[k] for k in sources[n - 1] if k in at]} for n in sorted(news[u])]
        return set(check_suggestion([steps[k - 1] for k in olds[u]], ingredients, {"steps": some}, level=level, amounts_stay=True).problems) if at else set()

    def together(helps: dict[int, set[str]]) -> tuple[int, ...] | None:
        """The first few of these that put everything right between them, or all of them but those that are not needed."""
        few = sorted((u for u in helps if helps[u]), key=lambda u: order((u,)))[:MOST_TOGETHER]
        apart = lambda some: sum(len(news[u]) for u in some) == len(set().union(*(news[u] for u in some)))  # noqa: E731
        for some in sorted((some for size in range(1, _MOST_AT_ONCE + 1) for some in combinations(few, size)
                            if apart(some) and set(wrong) <= set().union(*(helps[u] for u in some))), key=order):
            if some not in tried and tries >= most:
                return None
            if good(some):
                return some
        every: tuple[int, ...] = ()
        for u in few:
            every += (u,) if apart((*every, u)) else ()
        if len(every) <= _MOST_AT_ONCE or tries >= most or not good(every):
            return None
        for u in reversed(every):
            if tries < most and good(less := tuple(x for x in every if x != u)):
                every = less
        return every

    # First what the quick look finds. Only when that is not enough: put each back on its own, and see what it puts right in the whole.
    found = {u: alone(u) for u in range(len(units)) if not too_many((u,))}
    exact, plain = set().union(*found.values()), lambda x: re.sub(r"\d+", "", x)  # noqa: E731
    helps = {u: {w for w in wrong if w in some or w not in exact and plain(w) in {plain(x) for x in some}} for u, some in found.items()}
    best = together(helps)
    if best is None:
        for u in sorted(helps, key=lambda u: order((u,))):
            if tries < most:
                helps[u] |= set(wrong) - set(attempt((u,))[2])
        most += _MOST_AT_ONCE  # for what this found
        best = together(helps)
    if best is None:
        return None
    notes = []
    for u in sorted(best, key=lambda u: olds[u]):
        without = tuple(x for x in best if x != u)
        left = attempt(without)[2] if without else wrong
        why = _was_wrong(left) if left else "something in it belongs with another step that keeps its old words."
        notes.append(f"{_steps_named(olds[u])} under “Now” keep{'s' if len(olds[u]) == 1 else ''} the old words: {why}" if olds[u]
                     else f"A line that the AI had added is left out: {why}")
    other, again, _ = attempt(best)
    return other, again, notes


def _without_amounts(steps: list[dict], ingredients: list[dict], reply: dict, check: CheckResult, *, whole: bool) -> tuple[dict, list[str]]:
    """The AI's answer without the amounts it copied into steps, and what to say about it."""
    return _with_old_words(steps, ingredients, reply, check.added_amounts, _AMOUNT_ADDED, whole=whole)


def _with_old_words(steps: list[dict], ingredients: list[dict], reply: dict, wrong: dict[int, list[str]], why: str, *, whole: bool) -> tuple[dict, list[str]]:
    """The AI's answer without what is wrong in some new steps (number -> what), and what to say about it. A step that comes from one old
    step gets the old words back, in its new place. When that is not possible, or with ``whole``, everything that
    belongs to that change stays as it was."""
    said, left_out, notes = reply["steps"], {}, []

    def note(old: list[int], added: list[str]) -> None:
        notes.append(f"{_steps_named(old)} under “Now” keep{'s' if len(old) == 1 else ''} the old words: "
                     + why.format("”, “".join(added)))

    new = list(said)
    for change in single_changes(steps, ingredients, said):
        added = {n: wrong[n] for part in change for n in part["new"] if n in wrong}
        alone = {n: said[n - 1]["from"][0] for n in added if len(set(said[n - 1]["from"])) == 1
                 and sum(said[n - 1]["from"][0] in s["from"] for s in said) == 1}
        if added and (whole or len(alone) < len(added)):
            left_out |= {n: part for part in change for n in part["new"]}
            note(sorted(k for part in change for k in part["old"]), [a for all_ in added.values() for a in all_])
            continue
        for n, k in alone.items():
            new[n - 1] = {**said[n - 1], "text": steps[k - 1].get("text") or ""}
            note([k], added[n])
    return {**reply, "steps": [step for _, step in _put_back(new, left_out, steps)]}, notes


def suggest(ai: AiClient, suggestions: SuggestionStore, recipe: dict, *, level: str = "normal", links: bool = True, keep_clear: bool = False,
            now: Callable[[], datetime] = utc_now) -> Suggestion:
    """Make, check and save a suggestion. A failed one is logged, not saved."""
    try:
        s = make_suggestion(ai, recipe, level=level, links=links, keep_clear=keep_clear, now=now)
    except SuggestionRejected as exc:
        suggestions.log({"recipeId": recipe["id"], "slug": recipe["slug"], "name": recipe.get("name"),
                         "basedOnUpdatedAt": recipe["updatedAt"], **exc.data, "problems": exc.problems},
                        "failed-checks", now())
        raise
    except AiBadReply as exc:
        suggestions.log({"recipeId": recipe["id"], "slug": recipe["slug"], "name": recipe.get("name"),
                         "basedOnUpdatedAt": recipe["updatedAt"], "problems": [str(exc)]}, "bad-reply", now())
        raise
    s.path = suggestions.save(s.data)
    log.info("Suggestion saved for %r (%d steps -> %d)", recipe.get("name"), len(s.data["oldSteps"]),
             len(s.data["newSteps"]))
    return s


def follow_recipe(suggestions: SuggestionStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict | None:
    """The waiting suggestion, made to fit the recipe as it is now, or None if there is none (any more).

    If only something else changed (the ingredients were parsed), the same answer of the AI goes
    through all the checks again, now with the ingredients Mealie knows. If the steps are different
    or a check fails, the suggestion goes away, so that the AI can look again.
    """
    saved = suggestions.get(recipe["id"])
    if not saved or saved.get("basedOnUpdatedAt") == recipe["updatedAt"]:
        return saved
    try:
        texts = [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
        if texts != [s["text"] for s in saved["oldSteps"]]:
            raise SuggestionRejected("the steps were edited", [])
        new = _checked(recipe, saved["reply"], saved.get("model") or "", saved.get("level") or "normal",
                       saved.get("createdAt") or now().isoformat(), saved.get("lines"), saved.get("kept") or [], keep_clear=bool(saved.get("keepClear")))
    except (SuggestionRejected, NoChange, KeyError, TypeError) as exc:
        log.info("The suggestion for %r does not fit the recipe any more (%s)", recipe.get("name"), exc)
        suggestions.log(saved, "outdated", now())
        suggestions.remove(recipe["id"])
        return None
    suggestions.save(new.data)
    return new.data


def suggestions_after_parse(data_dir: Path, before: dict, after: dict, *,
                            now: Callable[[], datetime] = utc_now) -> None:
    """Companion parsed the ingredients: what the AI suggested before that still counts, if it fits."""
    from .tagging import TagSuggestionStore  # it imports this file
    try:
        suggestions = SuggestionStore(data_dir)
        saved = suggestions.get(after["id"])
        if saved and saved.get("basedOnUpdatedAt") == before["updatedAt"]:
            follow_recipe(suggestions, after, now=now)
        TagSuggestionStore(data_dir).moved(before, after)
    except (OSError, ValueError) as exc:  # never a reason to call the parse a failure
        log.warning("Could not look at the suggestions for %r (%s)", after.get("name"), exc)


def nothing_to_check(saved: dict) -> bool:
    """May this one be applied without asking (CLEANUP_AUTO)? Only if the page would show no warning, no step had to be
    put back, and the AI added nothing: not by its own words, and not without saying so (unsaid.py)."""
    return not any(saved.get(key) for key in ("problems", "warnings", "additions", "unsaid", "kept"))


def _steps_named(numbers: list[int]) -> str:
    n = [str(x) for x in numbers]
    return f"Step {n[0]}" if len(n) == 1 else f"Steps {', '.join(n[:-1])} and {n[-1]}"


def change_words(change: list[dict]) -> tuple[str, str]:
    """("Steps 2 and 3", "split"): which of the new steps, and what happened there."""
    new = [n for part in change for n in part["new"]]
    old = [n for part in change for n in part["old"]]
    if all(part.get("links") for part in change):
        return _steps_named(new), "same words, only linked ingredients"
    return _steps_named(new), ("added" if not old else "belong together" if len(change) > 1 else "" if len(old) == len(new) == 1 else
                   "split" if len(old) == 1 else "joined" if len(new) == 1 else "belong together")


def chosen_steps(saved: dict, recipe: dict, only: list[str]) -> list[dict]:
    """The steps with only these changes (their places in ``saved["changes"]``, from "0"); the rest of the recipe stays
    word for word. Raises CleanupRefused if that is not possible."""
    changes, original = saved.get("changes") or [], recipe.get("recipeInstructions") or []
    if not only:
        raise CleanupRefused("every change was switched off. Switch on at least one, or press Reject")
    parts = [part for change in changes for part in change]
    if (not set(only) <= {str(n) for n in range(len(changes))} or len(saved["newSteps"]) != len(saved["reply"]["steps"])
            or any(n > len(saved["newSteps"]) for part in parts for n in part["new"])
            or any(k > len(original) for part in parts for k in part["old"])):
        raise CleanupRefused(f"the saved changes for {recipe.get('name')} don't fit together. Press Suggest again")
    on, linked = {int(n) for n in only}, saved.get("linked") or []
    if len(on) == len(changes):
        return copy.deepcopy(saved["newSteps"])

    known = _lost_choices(original, saved["reply"], bool(saved.get("keepClear")))  # the page warned about these

    def put_together(on: set[int]) -> tuple[list[dict], list[str]]:
        left_out = {n: part for i, change in enumerate(changes) if i not in on for part in change for n in part["new"]}
        steps, reply = [], []
        for n, said in _put_back(saved["reply"]["steps"], left_out, original):
            same = len(said["from"]) == 1 and original[said["from"][0] - 1]
            keep = not n or same and (same.get("text") or "").strip() == saved["newSteps"][n - 1]["text"]
            step = _without_id(same) if keep else saved["newSteps"][n - 1]
            if keep and n and any(linked[n - 1:n]):  # the same words, with links
                step = {**step, "ingredientReferences": saved["newSteps"][n - 1]["ingredientReferences"]}
            steps.append(step)
            reply.append(said)
        check = check_suggestion(original, recipe.get("recipeIngredient") or [], {**saved["reply"], "steps": reply},
                                 level=saved.get("level") or "normal", amounts_stay="linked" in saved)
        early = _oven_too_early(original, {"steps": reply}) if check.ok else ""
        gone = [f"a choice would be gone: “{c}”" for k, (_, some) in _lost_choices(original, {"steps": reply}, bool(saved.get("keepClear"))).items() for c in some if c not in known.get(k, ("", ()))[1]]
        return copy.deepcopy(steps), [*check.problems, *([early] if early else []), *gone]

    steps, problems = put_together(on)
    if not problems:
        return steps
    off = [n for n in range(len(changes)) if n not in on]
    where = next((f"“{change_words(changes[n])[0]}” belongs with it, so switch that {word} too" for word, found in
                  (("on", (n for n in off if not put_together(on | {n})[1])),
                   ("off", (n for n in sorted(on) if len(on) > 1 and not put_together(on - {n})[1]))) for n in found),
                 "try other changes, or all of them")
    raise CleanupRefused(f"these changes don't work without the others ({problems[0]}): {where}")


def apply_suggestion(client: MealieClient, store: SnapshotStore, suggestions: SuggestionStore, recipe: dict, *,
                     dry_run: bool = False, ai_tag: str = "", unasked: bool = False, only: list[str] | None = None,
                     now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Write a saved suggestion. Refuses if the recipe changed since it was made.

    ``ai_tag`` (AI_TAG, empty = off) is added to the recipe, because the AI changed it. It is
    part of the same write, so ``undo`` takes the tag off again. ``only``: see ``chosen_steps``;
    None = everything.
    """
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No suggestion waiting for {recipe.get('name')!r}; run suggest first")
    if "oldSteps" not in saved or not saved.get("newSteps") or any(
            "text" not in s for s in [*saved["oldSteps"], *saved["newSteps"]]):
        raise Outdated(f"The saved suggestion for {recipe.get('name')!r} is incomplete; run suggest again "
                       "(reject removes it)")
    if saved.get("basedOnUpdatedAt") != recipe["updatedAt"]:
        raise Outdated(f"{recipe.get('name')!r} changed after the suggestion was made; "
                             "run suggest again (reject removes the old one)")
    old = recipe.get("recipeInstructions") or []
    if [s.get("text") or "" for s in old] != [s["text"] for s in saved["oldSteps"]]:
        raise Outdated(f"The steps of {recipe.get('name')!r} are not the ones the suggestion was made for")
    steps = copy.deepcopy(saved["newSteps"]) if only is None else chosen_steps(saved, recipe, only)
    there = {i.get("referenceId") for i in recipe.get("recipeIngredient") or []}
    if not {line["id"] for part in saved.get("linked") or [] for line in part} <= there:
        raise Outdated(f"The ingredients of {recipe.get('name')!r} are not the ones the suggestion was made for")
    left_out = 0 if only is None else len(saved["changes"]) - len(set(only))
    summary = f"{len(saved['oldSteps'])}->{len(steps)} steps"
    changes = {
        "recipeInstructions": steps,
        "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now())),
    }
    if ai_tag:
        tag = find_or_create_tag(client, ai_tag, create=not dry_run)
        if tag is None:  # dry run, tag does not exist yet
            tag = {"id": None, "name": ai_tag, "slug": None}
        changes["tags"] = with_tag(recipe.get("tags") or [], tag)
    result = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=dry_run,
                          note={"suggestionModel": saved.get("model"), "additions": saved.get("additions"),
                                **({"unasked": True} if unasked else {}),
                                **({"changesLeftOut": left_out} if left_out else {})}, now=now)
    if not dry_run:
        suggestions.log({**saved, "approved": sorted(set(only))} if left_out else saved, "applied", now())
        suggestions.remove(recipe["id"])
        from .tagging import TagSuggestionStore  # it imports this file
        # AI_TAG went on with the steps: a tag suggestion that waits for this recipe still fits.
        TagSuggestionStore(suggestions.root.parent).moved(recipe, result.recipe)
        log.info("Applied the suggestion to %r", recipe.get("name"))
    return result


def reject_suggestion(suggestions: SuggestionStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict:
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No suggestion waiting for {recipe.get('name')!r}")
    suggestions.log(saved, "rejected", now())
    suggestions.remove(recipe["id"])
    return saved


def _without_id(step: dict) -> dict:
    """Mealie gives steps new ids on every save; a split step would otherwise send one id twice."""
    return {k: v for k, v in step.items() if k != "id"}


# --- printing -----------------------------------------------------------------------------


def describe(saved: dict) -> list[str]:
    out = [f"{saved.get('name')}  ({saved.get('slug')})",
           f"Suggested by {saved.get('model')} at {saved.get('createdAt', '')[:16]}; "
           f"based on the recipe as saved at {saved.get('basedOnUpdatedAt')}", "", "Now:"]
    for n, s in enumerate(saved.get("oldSteps") or [], 1):
        out.append(f"  {n}. " + (f"[{s['title']}] " if s.get("title") else "") + s.get("text", ""))
        out += [f"     Summary: {s['summary']}"] if s.get("summary") else []
    out += ["", "Suggested:"]
    reply_steps = (saved.get("reply") or {}).get("steps") or []
    froms = [x.get("from") for x in reply_steps]
    linked = saved.get("linked") or []
    for n, s in enumerate(saved.get("newSteps") or reply_steps, 1):
        src = froms[n - 1] if n - 1 < len(froms) else None
        where = f" (from {', '.join(map(str, src))})" if src else ""
        out.append(f"  {n}.{where} " + (f"[{s['title']}] " if s.get("title") else "") + s.get("text", ""))
        out += [f"     Summary: {s['summary']}"] if s.get("summary") else []
        if n <= len(linked) and linked[n - 1]:
            out.append("     Linked ingredients: " + "; ".join(line["text"] for line in linked[n - 1]))
    if saved.get("textOnly"):
        out += ["", "No linked ingredients: the ingredient lines are only text in Mealie. Links need lines with an amount and a food."]
    out += [""] * bool(saved.get("kept")) + [f"  {text}" for text in saved.get("kept") or []]
    adds = saved.get("additions") or []
    out += ["", "Added by the AI: " + ("; ".join(adds) if adds else "nothing listed")]
    if saved.get("unsaid"):
        out.append("Added without saying so: " + "; ".join(saved["unsaid"]))
    warnings = saved.get("warnings") or []
    if warnings:
        out += ["", "Check before approving:"] + [f"  ! {w}" for w in warnings]
    words = saved.get("newWords") or []
    out.append("Words not in the original: " + (", ".join(words) if words else "none"))
    if saved.get("problems"):
        out += ["", "Failed checks:"] + [f"  - {p}" for p in saved["problems"]]
    return out
