"""The one way Companion changes a recipe, used by every feature (BRIEF "Shared core").

    snapshot (pending)  ->  re-read, edit guard  ->  PATCH  ->  check the answer
                        ->  snapshot (written)

- Only top-level fields in the change set are sent, each complete (Mealie replaces each
  field sent, whole).
- If the recipe changed after we read it (``updatedAt`` differs), nothing is sent.
- After the PATCH, the answer must show exactly what was sent, and the fields that were
  not sent must be unchanged. If not, ``VerifyError``: the caller stops all writing and
  alerts. The snapshot lets ``undo`` put it back.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import __version__, actor
from .httpclient import FORBIDDEN, NOT_FOUND, HttpError
from .log import get_logger
from .mealie import MealieClient
from .store import FAILED, PENDING, UNDONE, WRITTEN, Renames, SnapshotStore, read_json, utc_now, trimmed

log = get_logger("writer")

MARKERS = {"parse": "mealieCompanionParse", "cleanup": "mealieCompanionCleanup", "tags": "mealieCompanionTags",
           "tidy": "mealieCompanionTidy", "measure": "mealieCompanionMeasure",
           "names": "mealieCompanionNames", "titles": "mealieCompanionTitle",
           "easy": "mealieCompanionEasyOf"}  # in an Easy to follow copy: the id of the original
WRITABLE = ("name", "recipeIngredient", "recipeInstructions", "tags", "recipeCategory", "extras", "notes", "recipeServings", "nutrition")

# Fields that a PATCH of other fields must leave exactly as they were.
STABLE_FIELDS = ("id", "slug", "name", "description", "recipeServings", "recipeYield", "recipeYieldQuantity",
                 "totalTime", "prepTime", "performTime", "recipeCategory", "tools", "orgURL", "notes",
                 "nutrition", "settings", "userId", "householdId", "groupId", "createdAt", "recipeIngredient",
                 "recipeInstructions", "tags", "extras", "assets")


class EditedMeanwhile(Exception):
    """The recipe changed after we read it. Try again next cycle."""


class LeftAlone(EditedMeanwhile):
    """The recipe has the owner's "leave alone" tag (LEAVE_ALONE_TAG): nothing is changed. A kind of
    EditedMeanwhile, because someone may put the tag on while Companion is at work."""


def is_left_alone(recipe: dict, tag: str) -> bool:
    from .tagsettings import name_key
    return bool(tag) and any(name_key(t.get("name") or "") == name_key(tag) for t in recipe.get("tags") or [])


def refuse_left_alone(client: MealieClient, recipe: dict) -> None:
    if is_left_alone(recipe, client.leave_alone):
        raise LeftAlone(f"{recipe.get('name') or recipe['slug']!r} has the tag {client.leave_alone!r}, so Companion leaves it alone")


class VerifyError(Exception):
    """Mealie's answer does not match what was sent. Stop writing and alert."""


class UndoRefused(Exception):
    pass


class EditedSince(UndoRefused):
    """Someone edited the recipe after Companion's last write; ``force`` undoes anyway."""


class NotTheLatest(UndoRefused):
    """The change asked for (``only``) is not the one that would be undone now."""


@dataclass
class WriteResult:
    recipe: dict  # the recipe as Mealie returned it (or would be sent, in a dry run)
    body: dict  # what was (or would be) sent
    snapshot: Path | None
    dry_run: bool = False
    foods_left: tuple[str, ...] = ()  # undo: foods made for the change that stay in Mealie
    removed: bool = False  # undo of an Easy to follow copy: the copy was deleted


def marker_value(summary: str, now: datetime | None = None) -> str:
    now = now or utc_now()
    return f"{__version__} {now.strftime('%Y-%m-%dT%H:%M:%SZ')} {summary}"


def with_marker(extras: dict | None, feature: str, value: str) -> dict:
    merged = {k: v for k, v in (extras or {}).items()}
    merged[MARKERS[feature]] = value
    return merged


def with_tag(tags: list[dict], tag: dict) -> list[dict]:
    if any(t.get("id") == tag["id"] for t in tags):
        return copy.deepcopy(tags)
    return copy.deepcopy(tags) + [copy.deepcopy(tag)]


def find_or_create_tag(client: MealieClient, name: str, *, create: bool = True) -> dict | None:
    wanted = name.strip().lower()
    for tag in client.list_tags():
        if tag["name"].strip().lower() == wanted:
            return tag
    if not create:
        return None
    log.info("Creating tag %r", name)
    return client.create_tag(name)


# --- checking Mealie's answer --------------------------------------------------------


def _ids(items) -> list:
    return [(x or {}).get("id") for x in items or []]


QTY_ROUNDING = 0.00051  # Mealie keeps 3 decimals: 1/3 becomes 0.333


def _same_qty(a, b) -> bool:
    return abs(float(a or 0) - float(b or 0)) <= QTY_ROUNDING


def _compare_ingredients(sent: list, got: list) -> list[str]:
    if len(sent) != len(got):
        return [f"ingredient count {len(got)}, sent {len(sent)}"]
    problems = []
    for i, (a, b) in enumerate(zip(sent, got), 1):
        checks = {
            "referenceId": a.get("referenceId") == b.get("referenceId"),
            "title": (a.get("title") or "") == (b.get("title") or ""),
            "note": (a.get("note") or "") == (b.get("note") or ""),
            "quantity": _same_qty(a.get("quantity"), b.get("quantity")),
            "unit": (a.get("unit") or {}).get("id") == (b.get("unit") or {}).get("id"),
            "food": (a.get("food") or {}).get("id") == (b.get("food") or {}).get("id"),
            "originalText": (a.get("originalText") or "") == (b.get("originalText") or ""),
            "referencedRecipe": (a.get("referencedRecipe") or {}).get("id") == (b.get("referencedRecipe") or {}).get("id"),
            "substitutions": len(a.get("substitutions") or []) == len(b.get("substitutions") or []),
        }
        problems += [f"ingredient {i}: {name} differs" for name, ok in checks.items() if not ok]
    return problems


def _compare_notes(sent: list, got: list) -> list[str]:
    said = lambda notes: [((n or {}).get("title") or "", (n or {}).get("text") or "") for n in notes or []]  # noqa: E731
    return [] if said(sent) == said(got) else ["notes differ"]


def _compare_nutrition(sent: dict | None, got: dict | None) -> list[str]:
    """Mealie may give a recipe without any the full list of empty ones, so nothing and all empty is the same."""
    said = lambda x: {k: v for k, v in (x or {}).items() if v is not None}  # noqa: E731
    return [] if said(sent) == said(got) else ["nutrition differs"]


def _compare_steps(sent: list, got: list) -> list[str]:
    if len(sent) != len(got):
        return [f"step count {len(got)}, sent {len(sent)}"]
    problems = []
    for i, (a, b) in enumerate(zip(sent, got), 1):
        for key in ("text", "title", "summary", "durationSeconds"):
            if (a.get(key) or None) != (b.get(key) or None):
                problems.append(f"step {i}: {key} differs")
        # Their order says nothing, and Mealie does not promise to keep it.
        refs = lambda s, k: sorted(str(r.get("referenceId")) for r in s.get(k) or [])  # noqa: E731
        for key in ("ingredientReferences", "noteReferences"):
            if refs(a, key) != refs(b, key):
                problems.append(f"step {i}: {key} differ")
    return problems


def verify_answer(sent: dict, before: dict, after: dict) -> list[str]:
    """Problems with Mealie's answer; empty if it is what we expected."""
    problems: list[str] = []
    for key, value in sent.items():
        got = after.get(key)
        if key == "recipeIngredient":
            problems += _compare_ingredients(value, got or [])
        elif key == "recipeInstructions":
            problems += _compare_steps(value, got or [])
        elif key in ("tags", "recipeCategory"):
            if sorted(_ids(value)) != sorted(_ids(got)):
                problems.append(f"{key} differ")
        elif key == "extras":
            if {k: str(v) for k, v in value.items()} != {k: str(v) for k, v in (got or {}).items()}:
                problems.append("extras differ")
        elif key == "notes":
            problems += _compare_notes(value, got or [])
        elif key == "nutrition":
            problems += _compare_nutrition(value, got)
        elif got != value:
            problems.append(f"{key} differs")
    renamed = "name" in sent and sent["name"] != before.get("name")
    for key in STABLE_FIELDS:
        if key in sent:
            continue
        if key == "slug" and renamed:  # Mealie makes the address from the name
            if not (isinstance(after.get(key), str) and after[key]):
                problems.append("slug is missing")
            continue
        if key == "recipeInstructions":
            # Mealie gives every step a new id on each save; only the content must stay.
            changed = _compare_steps(before.get(key) or [], after.get(key) or [])
        elif key == "recipeIngredient":
            changed = _compare_ingredients(before.get(key) or [], after.get(key) or [])
        else:
            changed = before.get(key) != after.get(key)
        if changed:
            problems.append(f"{key} changed although it was not sent")
    if after.get("id") != before.get("id"):
        problems.append("answer is a different recipe")
    return problems


# --- names and addresses -------------------------------------------------------------

_LETTERS = str.maketrans({"ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe", "ø": "o", "Ø": "o", "đ": "d",
                          "Đ": "d", "ł": "l", "Ł": "l", "þ": "th", "Þ": "th"})


def slugify(name: str) -> str:
    """The address Mealie makes from a name, near enough to look it up. "" when it can't be told (other scripts)."""
    text = re.sub(r"'+", "-", name or "").translate(_LETTERS)
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    if any(c.isalpha() and not c.isascii() for c in text):
        return ""
    text = re.sub(r"(?<=\d),(?=\d)", "", text.replace("’", "").lower())
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def name_taken(client: MealieClient, recipe: dict, name: str) -> bool:
    """Another recipe already has the address this name would get, so Mealie would refuse the save."""
    slug = slugify(name)
    if not slug:
        return False
    try:
        return client.get_recipe(slug)["id"] != recipe["id"]
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            return False
        raise


# --- the write path ------------------------------------------------------------------


def apply_change(client: MealieClient, store: SnapshotStore, base: dict, changes: dict, *, feature: str,
                 note: dict | None = None, dry_run: bool = False,
                 now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Send ``changes`` (top-level fields, each complete) for the recipe read as ``base``."""
    unknown = set(changes) - set(WRITABLE)
    if unknown or not changes:
        raise ValueError(f"cannot write fields {sorted(unknown) or 'none'}")
    body = copy.deepcopy(changes)

    def check_tag(recipe: dict) -> None:
        if feature != "undo":
            refuse_left_alone(client, recipe)
        # "renewed": only sizes that Companion put there itself (measure_again.py)
        if feature not in ("undo", "easy", "easy-sync") and "renewed" not in (note or {}) and MARKERS["easy"] in (recipe.get("extras") or {}):
            raise LeftAlone(f"{recipe.get('name') or recipe['slug']!r} is an Easy to follow copy, which Companion "
                            "leaves as it is")

    check_tag(base)
    if dry_run:
        return WriteResult({**copy.deepcopy(base), **copy.deepcopy(body)}, body, None, dry_run=True)

    snapshot = {
        "companionVersion": __version__,
        "feature": feature,
        "recipeId": base["id"],
        "slug": base["slug"],
        "name": base.get("name"),
        "takenAt": now().isoformat(),
        "updatedAtBefore": base["updatedAt"],
        "updatedAtAfter": None,
        "status": PENDING,
        "old": {k: copy.deepcopy(base.get(k)) for k in body},
        "sent": body,
        **actor.current().stamp(),
        "markerValue": (body.get("extras") or {}).get(MARKERS.get(feature, ""), None),
        **(note or {}),
    }
    path = store.save(snapshot, now())
    landed = False  # our save reached Mealie, although its answer did not reach us

    def before_retry() -> dict | None:
        """A failed save is only sent again if nobody touched the recipe in the meantime."""
        nonlocal landed
        current = client.get_recipe(base["id"])
        if current["updatedAt"] == fresh["updatedAt"]:
            check_tag(current)
            return None
        if not verify_answer(body, fresh, current):
            return current  # the save did arrive
        marker = snapshot["markerValue"]
        landed = marker is not None and marker in (current.get("extras") or {}).values()
        raise EditedMeanwhile(f"{base['name']!r} was edited while it was being saved; the edit was left alone")

    try:
        fresh = client.get_recipe(base["id"])
        if fresh["updatedAt"] != base["updatedAt"]:
            raise EditedMeanwhile(f"{base['name']!r} changed while it was being processed; will retry")
        check_tag(fresh)
        after = client.patch_recipe(fresh["slug"], body, before_retry=before_retry)
    except EditedMeanwhile:
        if not landed:  # else it stays pending, so that undo can still find it
            store.update(path, status=FAILED, failure="edited meanwhile")
        raise
    except HttpError as exc:
        # A timeout or dropped connection might have reached Mealie: keep the snapshot
        # pending so undo can still find it. A clear refusal changed nothing.
        if exc.kind == FORBIDDEN or (exc.status is not None and 400 <= exc.status < 500):
            store.update(path, status=FAILED, failure=str(exc))
        raise

    store.update(path, status=WRITTEN, updatedAtAfter=after["updatedAt"])
    from .easy_sync import own_write  # here: it imports this module
    own_write(store.root.parent, fresh, after, feature)
    from . import as_is, easy, step_names  # here: they import this module
    as_is.follow_own_write(store.root.parent, fresh, after)
    easy.follow_own_write(store.root.parent, fresh, after)
    step_names.follow_own_write(store.root.parent, fresh, after)
    if "name" in body:
        from .titles import follow_rename  # here: titles imports this module
        follow_rename(store.root.parent, fresh, after)
    problems = verify_answer(body, fresh, after)
    if problems:
        store.update(path, verifyProblems=problems)
        raise VerifyError(f"Mealie's answer for {base['name']!r} is not what was sent: " + "; ".join(problems))
    return WriteResult(after, body, path)


# --- undo ----------------------------------------------------------------------------


def _latest_undoable(store: SnapshotStore, recipe: dict) -> tuple[Path, dict] | None:
    """The most recent change that is not itself an undo and has not been undone."""
    for path, snap in reversed(store.history(recipe["id"])):
        if snap["feature"] == "undo":
            continue
        if trimmed(snap):
            if snap["status"] == WRITTEN:
                raise UndoRefused(f"The last change to {recipe['name']!r} is too long ago: what is needed to undo it "
                                  "was thrown away (UNDO_DAYS)")
            continue
        if snap["status"] == WRITTEN:
            return path, snap
        if snap["status"] == PENDING:
            # Unknown whether the PATCH landed: only if the recipe carries its marker.
            marker = snap.get("markerValue")
            if marker and marker in (recipe.get("extras") or {}).values():
                return path, snap
    return None


def _last_write_time(store: SnapshotStore, recipe_id: str) -> str | None:
    """updatedAt after Companion's most recent successful write of any kind."""
    for _, snap in reversed(store.history(recipe_id)):
        if snap["status"] in (WRITTEN, UNDONE) and snap.get("updatedAtAfter"):
            return snap["updatedAtAfter"]
    return None


def undo(client: MealieClient, store: SnapshotStore, slug_or_id: str, *, force: bool = False,
         deleted: dict[str, str] | None = None, only: str | None = None,
         now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Revert the most recent change Companion made to a recipe.

    Running it again reverts the change before that, and so on. ``deleted`` (id -> name): tags
    and categories Companion itself deleted from Mealie; those the recipe had are made again.
    ``only``: the snapshot file name of the change someone looked at; nothing else is undone.
    """
    recipe = _recipe_for_undo(client, store, slug_or_id)
    found = _latest_undoable(store, recipe)
    if only and (found is None or found[0].name != only):
        raise NotTheLatest(f"That is not the latest change by Companion to {recipe['name']!r}")
    if not found:
        raise UndoRefused(f"No change by Companion to undo for {recipe['name']!r}")
    path, snap = found
    if snap.get("createdCopyOf"):
        return _remove_copy(client, store, recipe, path, now)
    last = _last_write_time(store, recipe["id"])
    edited, around = recipe["updatedAt"] != last, None
    if not edited:
        from . import measure_again  # here: it imports this module
        try:  # the other measurements were renewed after a person's edit: that edit stays
            around = measure_again.undo_around(store, recipe, path, snap)
            edited = around is None and _edited_between(store, recipe["id"], path)
        except measure_again.Unclear:
            edited = True
    if snap["status"] == WRITTEN and edited and not force:
        raise EditedSince(f"{recipe['name']!r} was changed after Companion's last write; "
                          "use --force to undo anyway (later edits to these fields are lost)")

    changes = copy.deepcopy(snap["old"]) if around is None else around
    _refuse_taken_name(client, recipe, changes)
    gone = _deleted_by_us(client, changes, deleted or {})
    missing = _missing_ids(client, changes, ignore=set(gone))
    if missing:
        raise UndoRefused(f"Cannot undo {recipe['name']!r}: it would refer to {', '.join(missing)} "
                          "that no longer exist (Mealie would create new ones)")
    _bring_back(client, changes, gone)
    # An older copy of the extras must not forget what was undone since: that would be done again.
    if "extras" in changes:
        kept = {k: v for k, v in (recipe.get("extras") or {}).items()
                if k in MARKERS.values() and str(v).endswith(" undone")}
        changes["extras"] = {**(changes["extras"] or {}), **kept}
    # Keep a marker so the recipe is not processed again straight away.
    feature_key = MARKERS.get(snap["feature"])
    if feature_key and snap["feature"] != "easy":  # there the marker says which recipe this is a copy of
        extras = changes.get("extras", recipe.get("extras") or {})
        changes["extras"] = {**(extras or {}), feature_key: marker_value("undone", now())}

    forced = snap["status"] == WRITTEN and edited
    result = apply_change(client, store, recipe, changes, feature="undo",
                          note={"undoes": path.name, **({"forced": True} if forced else {})}, now=now)
    store.update(path, status=UNDONE, undoneAt=now().isoformat())
    created = snap.get("createdFoods") or []
    if created:
        log.info("Undo of %r does not remove foods Companion created: %s", recipe["name"], ", ".join(created))
        result.foods_left = tuple(created)
    return result


def _edited_between(store: SnapshotStore, recipe_id: str, first: Path) -> bool:
    """Someone edited the recipe between that change and a later one by Companion. Asked for where changes of an easy
    copy were carried over: there are several of those in a row."""
    writes = [snap for path, snap in store.history(recipe_id) if path.name >= first.name and snap["status"] != FAILED]
    return any(snap.get("feature") == "easy-sync" for snap in writes) and any(
        a.get("updatedAtAfter") and b.get("updatedAtBefore") and a["updatedAtAfter"] != b["updatedAtBefore"]
        for a, b in zip(writes, writes[1:]))


def _remove_copy(client: MealieClient, store: SnapshotStore, recipe: dict, made: Path,
                 now: Callable[[], datetime]) -> WriteResult:
    """Undoing the making of a copy deletes it, but only while nobody has edited it since."""
    expected = None
    for path, snap in store.history(recipe["id"]):
        if path.name < made.name or snap["status"] == FAILED:
            continue
        if expected is not None and snap.get("updatedAtBefore") != expected:
            expected = None  # someone edited it between two of Companion's changes
            break
        expected = snap.get("updatedAtAfter")
        if expected is None:
            break
    if expected is None or recipe["updatedAt"] != expected:
        raise UndoRefused(f"{recipe['name']!r} was edited after Companion made it, so Companion won't delete it. "
                          "Delete it in Mealie yourself if you don't want it")
    client.delete_recipe(recipe["slug"])
    store.update(made, status=UNDONE, undoneAt=now().isoformat())
    from .easy import EasyStore
    EasyStore(store.root.parent).removed_copy(recipe["id"], now())
    return WriteResult(recipe, {}, made, removed=True)


def _recipe_for_undo(client: MealieClient, store: SnapshotStore, slug_or_id: str) -> dict:
    """Also by an address the recipe had before Companion changed its name."""
    try:
        return client.get_recipe(slug_or_id)
    except HttpError as exc:
        ids = Renames(store.root.parent).ids_for(slug_or_id) if exc.kind == NOT_FOUND else []
        if not ids:
            raise
        return client.get_recipe(ids[-1])


def _refuse_taken_name(client: MealieClient, recipe: dict, changes: dict) -> None:
    name = changes.get("name")
    if name and name != recipe.get("name") and name_taken(client, recipe, name):
        raise UndoRefused(f"Cannot put the old name back on {recipe['name']!r}: there is already a recipe with "
                          "that name")


def undo_to_take_back(history: list[tuple[Path, dict]]) -> tuple[Path, dict] | None:
    """The undo that can be taken back: only the very last thing Companion did to the recipe."""
    for path, snap in reversed(history):
        if snap.get("status") == FAILED:
            continue
        again = str(snap.get("undoes") or "").endswith("-undo.json")  # taken back before: undo the change itself
        ok = snap.get("feature") == "undo" and snap.get("status") == WRITTEN and not again and not trimmed(snap)
        return (path, snap) if ok else None
    return None


def take_back_undo(client: MealieClient, store: SnapshotStore, slug_or_id: str, *, only: str | None = None,
                   now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Put back what the last undo changed, edits that a forced undo overwrote included."""
    recipe = _recipe_for_undo(client, store, slug_or_id)
    found = undo_to_take_back(store.history(recipe["id"]))
    if only and (found is None or found[0].name != only):
        raise NotTheLatest(f"That undo is not the last thing Companion did to {recipe['name']!r}")
    if not found:
        raise UndoRefused(f"The last thing Companion did to {recipe['name']!r} is not an undo that can be taken back")
    path, snap = found
    if recipe["updatedAt"] != snap.get("updatedAtAfter"):
        raise UndoRefused(f"{recipe['name']!r} was edited after the undo, and taking it back would lose that edit")
    changes = copy.deepcopy(snap["old"])
    _refuse_taken_name(client, recipe, changes)
    missing = _missing_ids(client, changes)
    if missing:
        raise UndoRefused(f"Cannot take back the undo of {recipe['name']!r}: it would refer to {', '.join(missing)} "
                          "that no longer exist (Mealie would create new ones)")
    result = apply_change(client, store, recipe, changes, feature="undo", note={"undoes": path.name}, now=now)
    store.update(path, status=UNDONE, undoneAt=now().isoformat())
    original = path.with_name(str(snap.get("undoes")))
    if original.exists() and read_json(original).get("status") == UNDONE:
        store.update(original, status=WRITTEN)  # it is on the recipe again, so it can be undone again
    if snap.get("forced"):  # the person's edits are back too: an undo has to ask about them again
        store.update(result.snapshot, updatedAtAfter=None)
    return result


def _deleted_by_us(client: MealieClient, changes: dict, deleted: dict[str, str]) -> dict[str, str]:
    """The tags and categories in ``changes`` that Companion deleted and that are still gone."""
    gone: dict[str, str] = {}
    for key, items in (("tags", client.list_tags), ("recipeCategory", client.list_categories)):
        ours = {x["id"]: x.get("name") or deleted[x["id"]] for x in changes.get(key) or [] if x.get("id") in deleted}
        if ours:
            there = {x["id"] for x in items()}
            gone.update({i: n for i, n in ours.items() if i not in there})
    return gone


def _bring_back(client: MealieClient, changes: dict, gone: dict[str, str]) -> None:
    """Point ``changes`` at a tag with the same name: one made since, or a new one."""
    for key, items, create in (("tags", client.list_tags, client.create_tag),
                               ("recipeCategory", client.list_categories, client.create_category)):
        if not any(x.get("id") in gone for x in changes.get(key) or []):
            continue
        there = {x["name"].strip().casefold(): x for x in items()}
        new = []
        for x in changes[key]:
            if x.get("id") in gone:
                name = gone[x["id"]]
                found = there.get(name.strip().casefold())
                if found is None:
                    log.info("Undo makes %r again (Companion had deleted it)", name)
                    found = create(name)
                x = {k: found.get(k) for k in ("id", "name", "slug")}
            new.append(x)
        changes[key] = new


def _missing_ids(client: MealieClient, changes: dict, *, ignore: set[str] = frozenset()) -> list[str]:
    missing: list[str] = []
    lines = changes.get("recipeIngredient") or []
    if any(l.get("food") for l in lines):
        foods = {f["id"] for f in client.list_foods()}
        missing += [f"food {l['food'].get('name')!r}" for l in lines if l.get("food") and l["food"].get("id") not in foods]
    if any(l.get("unit") for l in lines):
        units = {u["id"] for u in client.list_units()}
        missing += [f"unit {l['unit'].get('name')!r}" for l in lines if l.get("unit") and l["unit"].get("id") not in units]
    if changes.get("tags"):
        tags = {t["id"] for t in client.list_tags()}
        missing += [f"tag {t.get('name')!r}" for t in changes["tags"]
                    if t.get("id") not in tags and t.get("id") not in ignore]
    if changes.get("recipeCategory"):
        cats = {c["id"] for c in client.list_categories()}
        missing += [f"category {c.get('name')!r}" for c in changes["recipeCategory"]
                    if c.get("id") not in cats and c.get("id") not in ignore]
    return missing
