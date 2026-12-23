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
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .ai import AiBadReply, AiClient
from .amounts import amount
from .cleanup_checks import SUGGESTION_SCHEMA, CheckResult, check_suggestion, single_changes
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, SnapshotStore, check_rows, read_checked, utc_now, write_json
from .writer import WriteResult, apply_change, find_or_create_tag, marker_value, with_marker, with_tag

log = get_logger("cleanup")
FEATURE = "cleanup"
MAX_REPLY_TOKENS = 1500  # small local models often have a 4096-token context

TASK = """You improve the written steps of a cooking recipe. You get the recipe name, its
ingredient lines and its numbered steps.

Rewrite the steps so they are clear, plain English, in a sensible order:
- Fix grammar and spelling. Use short sentences. Keep the cook's meaning.
- Put preparation where it is needed: something done "first" or needed by an earlier step
  moves earlier.
- Do not add new actions or techniques (no extra stirring, covering, resting, flipping and
  so on). The one exception: "Preheat the oven to ..." when the recipe already gives the
  oven temperature. Never invent an amount, temperature, time or ingredient. Never change
  one. Never claim a step makes food safe.
- Keep vague amounts as written ("a few handfuls of ice", "a pinch", "to taste", "about").
- Keep optional things optional ("you may need", "if desired", "optional").
- Keep every ingredient the steps mention. Do not add ingredients that the steps do not use.
- Keep the same number of steps unless merging or splitting clearly helps.
- For each new step, list in "from" the numbers of the original steps it comes from. Every
  original step number must appear at least once.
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
  oven temperature. Never invent""", """so on). Never invent"""),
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


# --- what the AI sees --------------------------------------------------------------------


def ingredient_line(ing: dict, *, fractions: bool = False) -> str:
    """One ingredient line as a person would read it. ``fractions``: for the web page; the AI gets decimals."""
    if ing.get("title") and not (ing.get("food") or ing.get("note")):
        return f"[{ing['title']}]"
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
        "ingredients": [line for line in (ingredient_line(i) for i in recipe.get("recipeIngredient") or []) if line],
        "steps": [{"number": n, **({"title": s["title"]} if (s.get("title") or "").strip() else {}),
                   "text": s.get("text") or ""}
                  for n, s in enumerate(recipe.get("recipeInstructions") or [], 1)],
    }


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


def make_suggestion(ai: AiClient, recipe: dict, *, level: str = "normal",
                    now: Callable[[], datetime] = utc_now) -> Suggestion:
    """Ask the AI and check the answer. Raises SuggestionRejected, AiBadReply or AiUnavailable."""
    steps = recipe.get("recipeInstructions") or []
    if not steps:
        raise CleanupRefused(f"{recipe.get('name')!r} has no steps to clean up")
    reply = ai.ask(TASKS[level], request_data(recipe), SUGGESTION_SCHEMA, schema_name="recipe_steps",
                   max_tokens=MAX_REPLY_TOKENS)
    return _checked(recipe, reply.data, reply.model, level, now().isoformat())


def _checked(recipe: dict, reply: dict, model: str, level: str, created_at: str) -> Suggestion:
    """The suggestion for this version of the recipe. Raises SuggestionRejected or NoChange."""
    steps = recipe.get("recipeInstructions") or []
    check = check_suggestion(steps, recipe.get("recipeIngredient") or [], reply, level=level)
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
        # what can be left out by itself, see chosen_steps
        "changes": single_changes(steps, recipe.get("recipeIngredient") or [], reply["steps"]) if check.ok else [],
    }
    if not check.ok:
        raise SuggestionRejected(f"The AI's suggestion for {recipe.get('name')!r} failed the checks",
                                 check.problems, data)
    if check.unchanged:
        raise NoChange(f"The AI suggests no changes for {recipe.get('name')!r}: its steps already read well")
    return Suggestion(recipe, check, data)


def suggest(ai: AiClient, suggestions: SuggestionStore, recipe: dict, *, level: str = "normal",
            now: Callable[[], datetime] = utc_now) -> Suggestion:
    """Make, check and save a suggestion. A failed one is logged, not saved."""
    try:
        s = make_suggestion(ai, recipe, level=level, now=now)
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
                       saved.get("createdAt") or now().isoformat())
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
    """May this one be applied without asking (CLEANUP_AUTO)? Only if the page would show no warning
    and the AI says it added nothing."""
    return not (saved.get("problems") or saved.get("warnings") or saved.get("additions"))


def change_words(change: list[dict]) -> tuple[str, str]:
    """("Steps 2 and 3", "split"): which of the new steps, and what happened there."""
    new = [str(n) for part in change for n in part["new"]]
    old = [n for part in change for n in part["old"]]
    where = f"Step {new[0]}" if len(new) == 1 else f"Steps {', '.join(new[:-1])} and {new[-1]}"
    return where, ("added" if not old else "belong together" if len(change) > 1 else "" if len(old) == len(new) == 1 else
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
    on = {int(n) for n in only}
    if len(on) == len(changes):
        return copy.deepcopy(saved["newSteps"])

    def put_together(on: set[int]) -> tuple[list[dict], list[str]]:
        left_out = {n: part for i, change in enumerate(changes) if i not in on for part in change for n in part["new"]}
        steps, reply = [], []
        for n, (new, said) in enumerate(zip(saved["newSteps"], saved["reply"]["steps"]), 1):
            part = left_out.get(n)
            if part is None:
                same = len(said["from"]) == 1 and original[said["from"][0] - 1]
                keep = same and (same.get("text") or "").strip() == new["text"]
                steps.append(_without_id(same) if keep else new)
                reply.append(said)
            elif n == part["new"][0]:  # what was there comes in its place
                steps += [_without_id(original[k - 1]) for k in part["old"]]
                reply += [{"text": original[k - 1].get("text") or "", "from": [k]} for k in part["old"]]
        check = check_suggestion(original, recipe.get("recipeIngredient") or [], {**saved["reply"], "steps": reply},
                                 level=saved.get("level") or "normal")
        return copy.deepcopy(steps), check.problems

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
    out += ["", "Suggested:"]
    reply_steps = (saved.get("reply") or {}).get("steps") or []
    froms = [x.get("from") for x in reply_steps]
    for n, s in enumerate(saved.get("newSteps") or reply_steps, 1):
        src = froms[n - 1] if n - 1 < len(froms) else None
        where = f" (from {', '.join(map(str, src))})" if src else ""
        out.append(f"  {n}.{where} " + (f"[{s['title']}] " if s.get("title") else "") + s.get("text", ""))
    adds = saved.get("additions") or []
    out += ["", "Added by the AI: " + ("; ".join(adds) if adds else "nothing listed")]
    warnings = saved.get("warnings") or []
    if warnings:
        out += ["", "Check before approving:"] + [f"  ! {w}" for w in warnings]
    words = saved.get("newWords") or []
    out.append("Words not in the original: " + (", ".join(words) if words else "none"))
    if saved.get("problems"):
        out += ["", "Failed checks:"] + [f"  - {p}" for p in saved["problems"]]
    return out
