"""Sort the tags already in Mealie once: keep, merge into a clean name, or remove.

    companion tags sort  ->  Mealie tags (+ example recipes)  ->  plain matching first  ->
    AI for the rest (in batches)  ->  mechanical checks  ->  proposal in tags.yml

Nothing in Mealie changes here. The result is written into ``tags.yml`` as a proposal
(``sorting: proposed``); tag clean-up acts only after the owner has read it and set
``sorting: reviewed``.

Rules the checks enforce, whatever the AI says:
* A tag that matches a name on the word list (ignoring case, plural, dashes) is never
  removed: same spelling = nothing to do, other spelling = merge into the list name.
* A merge must point at a name on the word list, a category, or an existing tag that is kept.
* Companion's own tags (the AI tag and the review tag) and names on ``never`` are left alone.
* A tag the AI did not answer for, or answered for in a way that breaks a rule, is left
  alone and reported; it is not guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable

from .ai import AiClient
from .log import get_logger
from .tagsettings import TagSettings, name_key

log = get_logger("tags")

BATCH = 40  # tags per AI request
EXAMPLES = 3  # recipe names sent with each tag
MAX_REPLY_TOKENS = 4096

KEEP, MERGE, REMOVE = "keep", "merge", "remove"

TASK = (
    "You tidy the tags of a home recipe collection in the Mealie app. The data has "
    "'existingTags' (each with how many recipes use it and a few example recipe names), "
    "'wordList' (the clean tag names the owner wants) and 'categories' (course names, used "
    "separately). For EVERY existing tag, answer once with an action:\n"
    "- 'keep': a useful tag someone would filter recipes by (an ingredient, flavour, diet, "
    "occasion, season, style). Keep it even if it is not on the word list.\n"
    "- 'merge': it means the same as a name on the word list, a category, or another existing "
    "tag you keep: a plural, a different spelling, or a SYNONYM (for example 'Beverage' and "
    "'Drink', 'Starter' and 'Appetizer', 'Gluten-less' and 'Gluten Free'). Put that name in "
    "'into', spelled exactly as given. Check every tag for a synonym on the word list or the "
    "categories before you keep it.\n"
    "- 'remove': junk that does not help find recipes: words copied from a website (like "
    "'Recipe'), parts of a recipe title, or words that only make sense inside one recipe's name.\n"
    "When unsure, choose 'keep'. Give a short reason in 'why'. Use the tag names exactly as given."
)

SORT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tags"],
    "properties": {
        "tags": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "action", "into", "why"],
                "properties": {
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": [KEEP, MERGE, REMOVE]},
                    "into": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
    },
}


@dataclass
class Decision:
    name: str
    action: str  # keep, merge, remove, or "" = left alone
    into: str = ""
    why: str = ""
    by: str = "ai"  # "ai" or "match" (plain name matching, no AI)
    recipes: int = 0


@dataclass
class SortResult:
    decisions: list[Decision] = field(default_factory=list)
    left_alone: list[Decision] = field(default_factory=list)  # with the reason in why
    skipped: list[str] = field(default_factory=list)  # Companion's own tags, never-list names
    clean: list[str] = field(default_factory=list)  # already spelled exactly as on the word list
    model: str = ""

    def of(self, action: str) -> list[Decision]:
        return [d for d in self.decisions if d.action == action]


def _examples(recipes: Iterable[dict]) -> dict[str, list[str]]:
    """Tag id -> a few recipe names using it."""
    out: dict[str, list[str]] = {}
    for r in recipes:
        for t in r.get("tags") or []:
            names = out.setdefault(t.get("id"), [])
            if len(names) < EXAMPLES:
                names.append(r.get("name") or "")
    return out


def sort_tags(ai: AiClient | None, tags: list[dict], recipes: Iterable[dict], settings: TagSettings, *,
              own_tags: Iterable[str] = ()) -> SortResult:
    """Decide keep / merge / remove for every existing tag. Raises AiUnavailable / AiBadReply."""
    result = SortResult()
    own = {name_key(n) for n in own_tags if n}
    # The word list without earlier sorting results, so sorting again looks at those tags anew.
    vocab = {name_key(n): n for n in replace(settings, keep=()).vocabulary()}
    cats = {name_key(n): n for n in settings.category_choices()}
    examples = _examples(recipes)

    for_ai: list[dict] = []
    for tag in sorted(tags, key=lambda t: t["name"].casefold()):
        name = tag["name"]
        key = name_key(name)
        count = int(tag.get("recipeCount") or 0)
        if key in own or settings.is_blocked(name):
            result.skipped.append(name)
        elif key in vocab:
            if vocab[key] == name:
                result.clean.append(name)
                continue
            result.decisions.append(Decision(name, MERGE, vocab[key], "same name as on the word list",
                                             by="match", recipes=count))
        else:
            for_ai.append({"name": name, "recipes": count, "examples": examples.get(tag.get("id"), [])})

    if for_ai and ai is None:
        raise ValueError("sorting needs the AI")
    data_lists = {"wordList": list(vocab.values()), "categories": list(cats.values())}
    replies: dict[str, dict] = {}
    for start in range(0, len(for_ai), BATCH):
        batch = for_ai[start:start + BATCH]
        reply = ai.ask(TASK, {"existingTags": batch, **data_lists}, SORT_SCHEMA, schema_name="tag_sorting",
                       max_tokens=MAX_REPLY_TOKENS)
        result.model = reply.model
        for item in reply.data["tags"]:
            replies.setdefault(name_key(item["name"]), item)  # the first answer for a name counts

    kept = {name_key(t["name"]) for t in for_ai
            if (replies.get(name_key(t["name"])) or {}).get("action") == KEEP}
    targets = {**{name_key(n): n for n in vocab.values()}, **cats}
    targets.update({name_key(t["name"]): t["name"] for t in for_ai if name_key(t["name"]) in kept})
    for t in for_ai:
        name, count = t["name"], t["recipes"]
        item = replies.get(name_key(name))
        if item is None:
            result.left_alone.append(Decision(name, "", why="the AI did not answer for it", recipes=count))
            continue
        action, why = item["action"], item["why"].strip()
        into = item["into"].strip()
        if action == MERGE:
            target = targets.get(name_key(into))
            if not into or target is None:
                result.left_alone.append(Decision(name, "", why=f"the AI wanted to merge it into {into!r}, "
                                                  "which is not on the list or kept", recipes=count))
                continue
            if target == name:  # "merge into itself" = keep; another spelling is a real merge
                action, target = KEEP, ""
            result.decisions.append(Decision(name, action, target, why, recipes=count))
        else:
            result.decisions.append(Decision(name, action, "", why, recipes=count))

    _fold_near_duplicates(result, cats)

    # A name something merges into is never removed.
    into = {name_key(d.into) for d in result.decisions if d.action == MERGE}
    for d in result.decisions:
        if d.action == REMOVE and name_key(d.name) in into:
            d.action, d.why = KEEP, "other tags merge into it"
    return result


def _fold_near_duplicates(result: SortResult, cats: dict[str, str]) -> None:
    """Kept tags that are the same name ("Drink" / "Drinks", or a category spelled another way)
    become one: the category spelling wins, then the tag on most recipes, then the shorter name."""
    groups: dict[str, list[Decision]] = {}
    for d in result.decisions:
        if d.action == KEEP:
            groups.setdefault(name_key(d.name), []).append(d)
    for key, group in groups.items():
        category = cats.get(key)
        if category is not None:
            winner_name = category
        else:
            winner_name = sorted(group, key=lambda d: (-d.recipes, len(d.name), d.name))[0].name
        for d in group:
            if d.name != winner_name:
                d.action, d.into, d.by = MERGE, winner_name, "match"
                d.why = f"same name as {winner_name}"
    # No chains: a merge into a name that is now merged itself points at the final name.
    final = {name_key(d.name): d.into for d in result.decisions if d.action == MERGE}
    for d in result.decisions:
        if d.action == MERGE and name_key(d.into) in final and final[name_key(d.into)] != d.into:
            d.into = final[name_key(d.into)]


def apply_to_settings(settings: TagSettings, result: SortResult) -> TagSettings:
    """The settings with this sorting as a proposal. Earlier entries for the same names are
    replaced; entries for other names (for example added by hand) stay."""
    sorted_keys = {name_key(d.name) for d in result.decisions}
    keep = [n for n in settings.keep if name_key(n) not in sorted_keys]
    remove = [n for n in settings.remove if name_key(n) not in sorted_keys]
    merge = {k: v for k, v in settings.merge.items() if name_key(k) not in sorted_keys}
    for d in result.decisions:
        if d.action == KEEP:
            keep.append(d.name)
        elif d.action == REMOVE:
            remove.append(d.name)
        elif d.action == MERGE:
            merge[d.name] = d.into
    # A merge target that is a category (not a tag yet) becomes a tag the AI may use.
    known = {name_key(n) for n in list(settings.vocabulary()) + keep}
    for target in merge.values():
        if name_key(target) not in known:
            keep.append(target)
            known.add(name_key(target))
    return replace(settings, keep=tuple(keep), remove=tuple(remove), merge=merge, sorting="proposed")


def describe(result: SortResult) -> list[str]:
    """Lines for the command's output."""
    lines: list[str] = []

    def section(title: str, items: list[Decision], fmt) -> None:
        if items:
            lines.append(f"{title} ({len(items)}):")
            lines.extend(f"  {fmt(d)}" for d in items)

    uses = lambda d: f"{d.recipes} recipe{'s' if d.recipes != 1 else ''}"  # noqa: E731
    section("Keep", result.of(KEEP), lambda d: f"{d.name}  ({uses(d)})")
    section("Merge", result.of(MERGE), lambda d: f"{d.name} -> {d.into}  ({uses(d)}; {d.why})")
    section("Remove", result.of(REMOVE), lambda d: f"{d.name}  ({uses(d)}; {d.why})")
    section("Left alone", result.left_alone, lambda d: f"{d.name}  ({d.why})")
    if result.clean:
        lines.append(f"Already on the word list: {', '.join(result.clean)}")
    if result.skipped:
        lines.append(f"Not sorted (Companion's own or on your never list): {', '.join(result.skipped)}")
    if not result.decisions and not result.left_alone:
        lines.append("Nothing to sort: every tag is already a clean name.")
    return lines
