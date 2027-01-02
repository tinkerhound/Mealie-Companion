"""The one way Companion changes a recipe, used by every feature (BRIEF "Shared core").

    snapshot (pending)  ->  re-read, edit guard  ->  PATCH  ->  check the answer
                        ->  snapshot (written)

- Only top-level fields in the change set are sent, each complete (Mealie replaces each
  field sent, whole).
- If the recipe changed after we read it (``updatedAt`` differs), nothing is sent.
- After the PATCH, the answer must show exactly what was sent, and the fields that were
  not sent must be unchanged. If not, ``VerifyError``: the caller stops all writing and
  alerts. The snapshot lets ``undo`` put it back.

One thing can't be sent with a PATCH: a photo. ``add_photo`` has Mealie fetch one for a recipe that has none, in the same steps.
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
from .mealie import LeaveAlone, MealieClient
from .store import FAILED, PENDING, UNDONE, WRITTEN, Renames, SnapshotStore, read_json, utc_now, trimmed

log = get_logger("writer")

MARKERS = {"parse": "mealieCompanionParse", "cleanup": "mealieCompanionCleanup", "tags": "mealieCompanionTags",
           "tidy": "mealieCompanionTidy", "measure": "mealieCompanionMeasure",
           "names": "mealieCompanionNames", "titles": "mealieCompanionTitle",
           "easy": "mealieCompanionEasyOf"}  # in an Easy to follow copy: the id of the original
WORDS = "words"  # the feature of food_words.py: a person said which food a word is
MARKERS[WORDS] = MARKERS["parse"]  # it finishes what parsing began
PHOTO = "photo"  # the feature of add_photo
ARCHIVE, UNARCHIVE = "archive", "unarchive"  # ARCHIVE_TAG on or off, by a person
REPAIR = "repair"  # the feature of repair.py: a bad import, by a person
MARKERS[REPAIR] = "mealieCompanionRepair"
WRITABLE = ("name", "recipeIngredient", "recipeInstructions", "tags", "recipeCategory", "extras", "notes", "recipeServings", "nutrition", "prepTime", "performTime")

# Fields that a PATCH of other fields must leave exactly as they were.
STABLE_FIELDS = ("id", "slug", "name", "description", "recipeServings", "recipeYield", "recipeYieldQuantity",
                 "totalTime", "prepTime", "performTime", "recipeCategory", "tools", "orgURL", "notes",
                 "nutrition", "settings", "userId", "householdId", "groupId", "createdAt", "recipeIngredient",
                 "recipeInstructions", "tags", "extras", "assets")


class EditedMeanwhile(Exception):
    """The recipe changed after we read it. Try again next cycle."""


class LeftAlone(EditedMeanwhile):
    """The recipe has a tag that keeps Companion away (LEAVE_ALONE_TAG, ARCHIVE_TAG): nothing is changed. A kind of
    EditedMeanwhile, because someone may put the tag on while Companion is at work."""

    way_out = "Take the tag off in Mealie first"


class OnlyTag(EditedMeanwhile):
    """ONLY_TAG or ONLY_USERS is set and the recipe is not one of those now: the service does nothing to it, and forgets nothing either."""


class DryPart(EditedMeanwhile):
    """This part stays in a dry run (DRY_RUN_PARTS). The last look for the service, which does not get this far."""


def has_tag(recipe: dict, tag: str) -> bool:
    from .tagsettings import name_key
    return bool(tag) and any(name_key(t.get("name") or "") == name_key(tag) for t in recipe.get("tags") or [])


def not_chosen(recipe: dict, config: Any) -> str:
    """ONLY_TAG and ONLY_USERS: why Companion by itself does nothing to this recipe, or "". With both set it needs both."""
    if config.only_tag and not has_tag(recipe, config.only_tag):
        return f"it does not have the tag “{config.only_tag}”"
    if config.only_users and str(recipe.get("userId") or "").lower() not in config.only_users.split(", "):
        return "nobody you chose under “Only recipes added by” added it"
    return ""


def without_tag(recipe: dict, tag: str) -> list[dict]:
    return [t for t in recipe.get("tags") or [] if not has_tag({"tags": [t]}, tag)]


def left_alone_by(recipe: dict, tags: LeaveAlone) -> str:
    """The tag that keeps Companion away from this recipe, or "". With both it is LEAVE_ALONE_TAG."""
    return next((tag for tag in (tags.tag, tags.archive) if has_tag(recipe, tag)), "")


def refuse_left_alone(client: MealieClient, recipe: dict) -> None:
    if tag := left_alone_by(recipe, client.leave_alone):
        archived = tag == client.leave_alone.archive
        exc = LeftAlone(f"{recipe.get('name') or recipe['slug']!r} {'is archived: it has the tag' if archived else 'has the tag'} {tag!r}, so Companion leaves it alone")
        if archived:
            exc.way_out = "Take it out of the archive first"
        raise exc
    if client.outside and client.outside(recipe):
        raise OnlyTag(f"{recipe.get('name') or recipe['slug']!r} is not one of the recipes chosen with ONLY_TAG or ONLY_USERS, so Companion does nothing to it by itself")


class PhotoUnclear(Exception):
    """Mealie gave no clear answer when it was asked to fetch a photo: it may still come."""


class VerifyError(Exception):
    """Mealie's answer does not match what was sent. Stop writing and alert."""


class NotNoted(OSError):
    """Mealie has the change, but Companion's own files could not be written after it (a full disk). An OSError, so it
    counts as Companion's own trouble. The snapshot stays as it was, and ``undo`` finds out later."""

    def __str__(self) -> str:
        return str(self.strerror)


class UndoRefused(Exception):
    pass


class AlreadyUndone(UndoRefused):
    """An earlier undo had reached Mealie without Companion being able to note it."""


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
    forgotten: str = ""  # undo of an answer about a word: what became of that word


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


def _instead(line: dict) -> list[tuple]:
    """What an ingredient can be replaced with. Mealie adds the food's name, and keeps no spaces around a note."""
    return [(x.get("substituteFoodId") or (x.get("substituteFood") or {}).get("id"), (x.get("note") or "").strip()) for x in line.get("substitutions") or []]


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
            "substitutions": _instead(a) == _instead(b),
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


def _bare_name(name: str) -> str:
    """As Mealie compares the names of foods and units, near enough: small letters, no accents, single spaces."""
    text = unicodedata.normalize("NFKD", " ".join(str(name).split()).lower().translate(_LETTERS))
    return "".join(c for c in text if not (unicodedata.combining(c) and ord(c) < 0x370))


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


def has_photo(recipe: dict) -> bool:
    """Mealie writes "no image" when an import found none."""
    return str(recipe.get("image") or "").strip().lower() not in ("", "no image")


def _only_unarchives(client: MealieClient, recipe: dict, body: dict | None) -> bool:
    """The one change that an archived recipe gets: its tags as they are, without the archive tag, and nothing else."""
    tag = client.leave_alone.archive
    return bool(tag) and left_alone_by(recipe, client.leave_alone) == tag and body == {"tags": without_tag(recipe, tag)}


def _check_tag(client: MealieClient, recipe: dict, feature: str, note: dict | None = None, body: dict | None = None) -> None:
    if feature == UNARCHIVE:
        if not _only_unarchives(client, recipe, body):
            refuse_left_alone(client, recipe)
            raise EditedMeanwhile(f"{recipe.get('name') or recipe['slug']!r} is not in the archive any more")
    elif feature != "undo":
        refuse_left_alone(client, recipe)
    of = (recipe.get("extras") or {}).get(MARKERS["easy"])
    if feature == REPAIR and of and (note or {}).get("copyOf") == of:  # a person repaired the original, and said yes to this for the copy too (repair_copy.py)
        return
    # "renewed": only sizes that Companion put there itself (measure_again.py)
    if feature not in ("undo", "easy", "easy-sync") and "renewed" not in (note or {}) and MARKERS["easy"] in (recipe.get("extras") or {}):
        raise LeftAlone(f"{recipe.get('name') or recipe['slug']!r} is an Easy to follow copy, which Companion "
                        "leaves as it is")


def _new_snapshot(base: dict, feature: str, sent: dict, now: datetime) -> dict:
    return {
        "companionVersion": __version__,
        "feature": feature,
        "recipeId": base["id"],
        "slug": base["slug"],
        "name": base.get("name"),
        "takenAt": now.isoformat(),
        "updatedAtBefore": base["updatedAt"],
        "updatedAtAfter": None,
        "status": PENDING,
        "old": {k: copy.deepcopy(base.get(k)) for k in sent},
        "sent": sent,
        **actor.current().stamp(),
    }


def _note(store: SnapshotStore, path: Path, recipe: dict, **changes) -> None:
    """In a snapshot, after Mealie took the change."""
    try:
        store.update(path, **changes)
    except OSError as exc:
        raise NotNoted(exc.errno, f"{recipe.get('name') or recipe['slug']!r} was changed in Mealie, but Companion could not note that in its "
                                  f"data folder ({exc.strerror or type(exc).__name__})") from exc


def _follow_own_write(store: SnapshotStore, before: dict, after: dict, feature: str, undone: str = "") -> None:
    """Tell the others that this was Companion and not a person. ``undone``: the feature of the change that an undo takes off, or puts back."""
    from .easy_sync import own_write  # here: it imports this module
    own_write(store.root.parent, before, after, WORDS if undone == WORDS else feature)
    from . import as_is, easy, step_names  # here: they import this module
    as_is.follow_own_write(store.root.parent, before, after)
    easy.follow_own_write(store.root.parent, before, after)
    step_names.follow_own_write(store.root.parent, before, after)
    from . import repair
    repair.follow_own_write(store.root.parent, before, after, (feature, undone))


def _first_feature(path: Path, snap: dict) -> str:
    """The feature of the change that this undo, or this undo of an undo, is about. "" for no undo."""
    feature = ""
    while snap.get("undoes") and (undone := path.with_name(str(snap["undoes"]))).is_file():
        snap = read_json(undone)
        feature = snap.get("feature") or ""
    return feature


def _foods_and_units(recipe: dict) -> list:
    return [(_ids([line.get("food")]), _ids([line.get("unit")])) for line in recipe.get("recipeIngredient") or []]


def _refuse_merged_away(client: MealieClient, data_dir: Path, lines: list | None, name: str) -> None:
    """Mealie makes a food or unit again when it gets an id that is gone. So nothing that was read or saved before Companion merged two
    of them (a list of foods, a suggestion, an older version) may bring the old one back."""
    from .merge import may_be_gone  # here: it imports this module
    if lines and may_be_gone(data_dir, lines) and (missing := _missing_ids(client, {"recipeIngredient": lines})):
        raise EditedMeanwhile(f"{name!r} was not saved: it would use {', '.join(dict.fromkeys(missing))}, which was merged into another one in the meantime")


def apply_change(client: MealieClient, store: SnapshotStore, base: dict, changes: dict, *, feature: str,
                 note: dict | None = None, dry_run: bool = False,
                 now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Send ``changes`` (top-level fields, each complete) for the recipe read as ``base``."""
    unknown = set(changes) - set(WRITABLE) - ({"description"} if feature in (REPAIR, "undo") else set())
    if unknown or not changes:
        raise ValueError(f"cannot write fields {sorted(unknown) or 'none'}")
    body = copy.deepcopy(changes)

    _check_tag(client, base, feature, note, body)
    if dry_run:
        return WriteResult({**copy.deepcopy(base), **copy.deepcopy(body)}, body, None, dry_run=True)
    if feature in client.dry_features:
        raise DryPart(f"{base['name']!r} was not changed: this part of Companion is in a dry run")

    _note_lost_undo(store, base, now)  # after this write the recipe can't tell any more
    snapshot = {
        **_new_snapshot(base, feature, body, now()),
        "markerValue": (body.get("extras") or {}).get(MARKERS.get(feature, ""), None),
        **(note or {}),
    }
    path = store.save(snapshot, now())
    landed = False  # our save reached Mealie, although its answer did not reach us

    def before_retry() -> dict | None:
        """A failed save is only sent again if nobody touched the recipe in the meantime."""
        nonlocal landed
        current = client.get_recipe(base["id"])
        if current["updatedAt"] == fresh["updatedAt"] and _foods_and_units(current) == _foods_and_units(fresh):
            _check_tag(client, current, feature, note, body)
            return None
        if not verify_answer(body, fresh, current):
            return current  # the save did arrive
        marker = snapshot["markerValue"]
        landed = marker is not None and marker in (current.get("extras") or {}).values()
        raise EditedMeanwhile(f"{base['name']!r} was edited while it was being saved; the edit was left alone")

    try:
        fresh = client.get_recipe(base["id"])
        # Merging two foods in Mealie may leave the time as it was. Sending the old food would make it again.
        if fresh["updatedAt"] != base["updatedAt"] or _foods_and_units(fresh) != _foods_and_units(base):
            raise EditedMeanwhile(f"{base['name']!r} changed while it was being processed; will retry")
        _refuse_merged_away(client, store.root.parent, body.get("recipeIngredient"), base["name"])
        _check_tag(client, fresh, feature, note, body)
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

    not_noted = None
    try:
        _note(store, path, base, status=WRITTEN, updatedAtAfter=after["updatedAt"])
    except NotNoted as exc:  # the answer is still checked first
        not_noted = exc
    _follow_own_write(store, fresh, after, feature, _first_feature(path, note or {}))
    if "name" in body:
        from .titles import follow_rename  # here: titles imports this module
        follow_rename(store.root.parent, fresh, after)
    problems = verify_answer(body, fresh, after)
    if problems:
        try:
            store.update(path, verifyProblems=problems)
        except OSError as exc:
            log.error("Could not note what is wrong with %r (%s)", base["name"], exc)
        raise VerifyError(f"Mealie's answer for {base['name']!r} is not what was sent: " + "; ".join(problems))
    if not_noted:
        raise not_noted
    return WriteResult(after, body, path)


# --- a photo ---------------------------------------------------------------------------


def _no_answer(exc: HttpError) -> bool:
    """It may have been done all the same. (A clear refusal changed nothing.)"""
    return exc.status is None or exc.status >= 500 or exc.status == 408


def add_photo(client: MealieClient, store: SnapshotStore, base: dict, url: str, *, dry_run: bool = False,
              now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Have Mealie fetch the picture at ``url`` for the recipe read as ``base``, which has no photo. Never replaces one.

    Raises ``PhotoUnclear`` when Mealie gave no answer. The snapshot then stays pending, and a photo that is there or turns up later is
    never taken for ours: a person may have put it there, and undo would delete it."""
    def check(recipe: dict) -> None:
        _check_tag(client, recipe, PHOTO)
        if has_photo(recipe):
            raise EditedMeanwhile(f"{recipe.get('name') or recipe['slug']!r} has a photo by now")

    check(base)
    sent = {"image": url}
    if dry_run:
        return WriteResult(copy.deepcopy(base), sent, None, dry_run=True)
    _note_lost_undo(store, base, now)
    path = store.save(_new_snapshot(base, PHOTO, sent, now()), now())
    try:
        fresh = client.get_recipe(base["id"])
        if fresh["updatedAt"] != base["updatedAt"]:
            raise EditedMeanwhile(f"{base['name']!r} changed while it was being processed")
        check(fresh)
    except (EditedMeanwhile, HttpError) as exc:  # nothing was asked yet
        store.update(path, status=FAILED, failure=str(exc))
        raise
    for earlier, snap in store.history(base["id"]):
        if earlier != path and snap["feature"] == PHOTO and snap["status"] == PENDING:
            store.update(earlier, status=FAILED, failure="the photo never came")
    try:
        client.add_photo(fresh["slug"], url)
    except HttpError as exc:
        if _no_answer(exc):
            raise PhotoUnclear(str(exc)) from exc
        store.update(path, status=FAILED, failure=str(exc))
        raise
    try:
        after = client.get_recipe(base["id"])
    except HttpError as exc:
        raise PhotoUnclear(str(exc)) from exc
    problems = verify_answer({}, fresh, after) + ([] if has_photo(after) else ["the photo is not there"])
    _note(store, path, base, status=WRITTEN, updatedAtAfter=after["updatedAt"], imageAfter=after.get("image"))
    _follow_own_write(store, fresh, after, PHOTO)
    if problems:
        store.update(path, verifyProblems=problems)
        raise VerifyError(f"{base['name']!r} is not as expected after adding a photo: " + "; ".join(problems))
    return WriteResult(after, sent, path)


def _photo_is_ours(snap: dict, recipe: dict) -> bool:
    """Mealie gives every photo a new key."""
    return has_photo(recipe) and recipe["image"] == snap.get("imageAfter")


def _refuse_other_photo(store: SnapshotStore, recipe: dict, path: Path) -> None:
    """Steps aside for good, so that the changes before it can still be undone."""
    store.update(path, photoGone=True)
    raise UndoRefused(f"The photo of {recipe['name']!r} is not the one that Companion added: someone put in another one, so it stays"
                      if has_photo(recipe) else f"The photo that Companion added to {recipe['name']!r} is not there any more")


def _remove_photo(client: MealieClient, store: SnapshotStore, recipe: dict, added: Path, snap: dict,
                  now: Callable[[], datetime]) -> WriteResult:
    """Undoing a photo deletes it. Only the photo changes, so edits made to the recipe since then stay."""
    path = store.save({**_new_snapshot(recipe, "undo", {"image": None}, now()), "undoes": added.name}, now())
    try:
        fresh = client.get_recipe(recipe["id"])
        if fresh["updatedAt"] != recipe["updatedAt"] or not _photo_is_ours(snap, fresh):
            raise EditedMeanwhile(f"{recipe['name']!r} was edited at the same moment")
    except (EditedMeanwhile, HttpError) as exc:
        store.update(path, status=FAILED, failure=str(exc))
        raise
    lost = None
    try:
        client.delete_photo(fresh["slug"])
    except HttpError as exc:
        if not _no_answer(exc):
            store.update(path, status=FAILED, failure=str(exc))
            raise
        lost = exc
    after = client.get_recipe(recipe["id"])
    problems = verify_answer({}, fresh, after) + (["the photo is still there"] if has_photo(after) else [])
    if lost and problems:
        raise lost
    _note(store, path, recipe, status=WRITTEN, updatedAtAfter=after["updatedAt"])
    _note(store, added, recipe, status=UNDONE, undoneAt=now().isoformat())
    _follow_own_write(store, fresh, after, "undo")
    if problems:
        store.update(path, verifyProblems=problems)
        raise VerifyError(f"{recipe['name']!r} is not as expected after removing the photo: " + "; ".join(problems))
    return WriteResult(after, {"image": None}, path)


# --- undo ----------------------------------------------------------------------------


def _latest_undoable(store: SnapshotStore, recipe: dict) -> tuple[Path, dict] | None:
    """The most recent change that is not itself an undo and has not been undone."""
    seen = set((recipe.get("extras") or {}).values())  # the markers there now, and further back in the loop those of before
    for path, snap in reversed(store.history(recipe["id"])):
        # A later change of the same kind takes the place of the marker, but it noted the one it found.
        later, seen = seen, seen | set(((snap.get("old") or {}).get("extras") or {}).values())
        if snap["feature"] == "undo":
            continue
        if snap["feature"] == PHOTO and not _photo_is_ours(snap, recipe):  # someone else's now, or never came
            continue
        if trimmed(snap):
            if snap["status"] == WRITTEN:
                raise UndoRefused(f"The last change to {recipe['name']!r} is too long ago: what is needed to undo it "
                                  "was thrown away (UNDO_DAYS)")
            continue
        if snap["status"] == WRITTEN:
            return path, snap
        if snap["status"] == PENDING:
            # Unknown whether the PATCH landed: only if the recipe carries its marker, or carried it at a later change.
            marker = snap.get("markerValue")
            if marker and marker in later:
                return path, snap
            if not marker and snap["feature"] == "easy-sync" and _still_there(snap, recipe):  # has none, but the recipe says just what it sent
                return path, snap
    return None


def _last_write_time(store: SnapshotStore, recipe_id: str) -> str | None:
    """updatedAt after Companion's most recent successful write of any kind."""
    for _, snap in reversed(store.history(recipe_id)):
        if snap["status"] in (WRITTEN, UNDONE) and snap.get("updatedAtAfter"):
            return snap["updatedAtAfter"]
    return None


def _last(store: SnapshotStore, recipe_id: str) -> tuple[Path, dict] | None:
    """The newest change that reached Mealie, or may have."""
    return next(((path, snap) for path, snap in reversed(store.history(recipe_id)) if snap["status"] != FAILED), None)


def _note_lost_undo(store: SnapshotStore, recipe: dict, now: Callable[[], datetime]) -> str | None:
    """The last undo is in the recipe, but that was never (wholly) noted, because of a full disk or a lost answer: note it
    now. Returns the feature that was undone. Only when the recipe says just what the undo sent. Whether a person changed something
    else since is not known, so ``updatedAtAfter`` stays empty: then nothing counts as untouched."""
    last = _last(store, recipe["id"])
    if not last or last[1]["feature"] != "undo" or last[1].get("verifyProblems") or trimmed(last[1]):
        return None
    path, snap = last
    undone = path.with_name(str(snap.get("undoes")))
    if not undone.is_file() or (was := read_json(undone))["status"] == UNDONE:
        return None
    there = not has_photo(recipe) if "image" in snap["sent"] else not verify_answer(snap["sent"], recipe, recipe) and _still_there(snap, recipe)
    if not there:
        return None
    if was["feature"] == "undo":  # an undo that was taken back: the change itself is on the recipe again
        original = path.with_name(str(was.get("undoes")))
        if original.is_file() and read_json(original)["status"] == UNDONE:
            _note(store, original, recipe, status=WRITTEN)
    if snap["status"] == PENDING:
        _note(store, path, recipe, status=WRITTEN, notedLate=True)
    _note(store, undone, recipe, status=UNDONE, undoneAt=now().isoformat())
    log.info("The last undo of %r had reached Mealie; that is noted now", recipe.get("name"))
    return was["feature"]


def undo(client: MealieClient, store: SnapshotStore, slug_or_id: str, *, force: bool = False,
         deleted: dict[str, str] | None = None, only: str | None = None,
         now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Revert the most recent change Companion made to a recipe.

    Running it again reverts the change before that, and so on. ``deleted`` (id -> name): tags
    and categories Companion itself deleted from Mealie; those the recipe had are made again.
    ``only``: the snapshot file name of the change someone looked at; nothing else is undone.
    """
    recipe = _recipe_for_undo(client, store, slug_or_id)
    if _note_lost_undo(store, recipe, now) not in (None, "undo"):
        raise AlreadyUndone(f"{recipe['name']!r} is already as it was before that change: the last undo did reach Mealie, only "
                            "noting it had failed. It is noted now")
    for path, snap in store.history(recipe["id"]) if only else ():
        if path.name == only and snap["feature"] == PHOTO and snap["status"] == WRITTEN and not _photo_is_ours(snap, recipe):
            _refuse_other_photo(store, recipe, path)
    found = _latest_undoable(store, recipe)
    if only and (found is None or found[0].name != only):
        raise NotTheLatest(f"That is not the latest change by Companion to {recipe['name']!r}")
    if not found:
        raise UndoRefused(f"No change by Companion to undo for {recipe['name']!r}")
    path, snap = found
    if snap.get("createdCopyOf"):
        return _remove_copy(client, store, recipe, path, now)
    if snap["feature"] == PHOTO:
        return _remove_photo(client, store, recipe, path, snap, now)
    last = _last_write_time(store, recipe["id"])
    edited, around = recipe["updatedAt"] != last, None
    if not edited:
        from . import measure_again  # here: it imports this module
        try:  # the other measurements were renewed after a person's edit: that edit stays
            around = measure_again.undo_around(store, recipe, path, snap)
            edited = around is None and _edited_between(store, recipe["id"], path)
        except measure_again.Unclear:
            edited = True
    late = _last(store, recipe["id"])[1].get("notedLate")
    if (snap["status"] == PENDING or late) and around is None:  # when it was saved is not known, so only what it says can tell
        edited = not _still_there(snap, recipe)
    elif not edited and around is None:
        edited = _chain_broken(store, recipe["id"], path) and not _still_there(snap, recipe)
    if edited and not force:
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

    result = apply_change(client, store, recipe, changes, feature="undo",
                          note={"undoes": path.name, **({"forced": True} if edited else {}), **({"measured": snap["measured"]} if snap.get("measured") else {})}, now=now)
    _note(store, path, recipe, status=UNDONE, undoneAt=now().isoformat())
    created = snap.get("createdFoods") or []
    if created:
        log.info("Undo of %r does not remove foods Companion created: %s", recipe["name"], ", ".join(created))
        result.foods_left = tuple(created)
    if snap["feature"] == WORDS:
        from .food_words import undone  # here: it imports this module
        result.forgotten = undone(store.root.parent, snap)
    elif snap["feature"] == "parse":
        from .food_words import parse_undone
        parse_undone(store, result)
    return result


def _still_there(snap: dict, recipe: dict) -> bool:
    """What a change wrote is in the recipe just as it was written, so undoing it loses nothing of a person."""
    ours = set(MARKERS.values())  # these say what Companion did since
    plain = lambda extras: {k: v for k, v in (extras or {}).items() if k not in ours}  # noqa: E731
    sent = {k: plain(v) if k == "extras" else v for k, v in snap["sent"].items()}
    instead = lambda lines: [[(x.get("substituteFoodId") or (x.get("substituteFood") or {}).get("id"), x.get("note") or "") for x in i.get("substitutions") or []]  # noqa: E731
                             for i in lines or []]
    return not verify_answer(sent, recipe, {**recipe, "extras": plain(recipe.get("extras"))} if "extras" in sent else recipe) and (
        "recipeIngredient" not in sent or instead(sent["recipeIngredient"]) == instead(recipe.get("recipeIngredient")))


def _chain_broken(store: SnapshotStore, recipe_id: str, first: Path) -> bool:
    """From that change on, the recipe was not always as Companion had left it the time before, or that is not known."""
    writes = [snap for _, snap in store.since(recipe_id, first) if snap["status"] != FAILED]
    return any(not a.get("updatedAtAfter") or a["updatedAtAfter"] != b.get("updatedAtBefore") for a, b in zip(writes, writes[1:]))


def _edited_between(store: SnapshotStore, recipe_id: str, first: Path) -> bool:
    """Someone edited the recipe between that change and a later one by Companion. Asked for where changes of an easy
    copy were carried over (there are several of those in a row), and where a photo was added: undoing that asks nothing."""
    writes = [snap for _, snap in store.since(recipe_id, first) if snap["status"] != FAILED]
    return any(snap.get("feature") in ("easy-sync", PHOTO) for snap in writes) and any(
        a.get("updatedAtAfter") and b.get("updatedAtBefore") and a["updatedAtAfter"] != b["updatedAtBefore"]
        for a, b in zip(writes, writes[1:]))


def _remove_copy(client: MealieClient, store: SnapshotStore, recipe: dict, made: Path,
                 now: Callable[[], datetime]) -> WriteResult:
    """Undoing the making of a copy deletes it, but only while nobody has edited it since."""
    expected = None
    for _, snap in store.since(recipe["id"], made):
        if snap["status"] == FAILED:
            continue
        if expected is not None and snap.get("updatedAtBefore") != expected:
            expected = None  # someone edited it between two of Companion's changes
            break
        expected = snap.get("updatedAtAfter")
        if expected is None:  # stopped before Mealie's answer came, or a full disk
            raise UndoRefused(f"Companion could not finish noting a change to {recipe['name']!r}, so it can't tell whether someone edited it since, "
                              "and won't delete it. Delete it in Mealie yourself if you don't want it")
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
        ok = ok and not str(snap.get("undoes") or "").endswith(f"-{PHOTO}.json")  # the photo is gone: look it up again
        return (path, snap) if ok else None
    return None


def take_back_undo(client: MealieClient, store: SnapshotStore, slug_or_id: str, *, only: str | None = None,
                   now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Put back what the last undo changed, edits that a forced undo overwrote included."""
    recipe = _recipe_for_undo(client, store, slug_or_id)
    if _note_lost_undo(store, recipe, now) == "undo":
        raise AlreadyUndone(f"The undo of {recipe['name']!r} was taken back already: that did reach Mealie, only noting it had failed. "
                            "It is noted now")
    found = undo_to_take_back(store.history(recipe["id"]))
    if only and (found is None or found[0].name != only):
        raise NotTheLatest(f"That undo is not the last thing Companion did to {recipe['name']!r}")
    if not found:
        raise UndoRefused(f"The last thing Companion did to {recipe['name']!r} is not an undo that can be taken back")
    path, snap = found
    if recipe["updatedAt"] != snap.get("updatedAtAfter") and not (snap.get("notedLate") and _still_there(snap, recipe)):
        raise UndoRefused(f"{recipe['name']!r} was edited after the undo, and taking it back would lose that edit")
    changes = copy.deepcopy(snap["old"])
    _refuse_taken_name(client, recipe, changes)
    missing = _missing_ids(client, changes)
    if missing:
        raise UndoRefused(f"Cannot take back the undo of {recipe['name']!r}: it would refer to {', '.join(missing)} "
                          "that no longer exist (Mealie would create new ones)")
    result = apply_change(client, store, recipe, changes, feature="undo", note={"undoes": path.name}, now=now)
    original = path.with_name(str(snap.get("undoes")))
    if original.exists() and read_json(original).get("status") == UNDONE:
        _note(store, original, recipe, status=WRITTEN)  # it is on the recipe again, so it can be undone again
    _note(store, path, recipe, status=UNDONE, undoneAt=now().isoformat())
    if snap.get("forced"):  # the person's edits are back too: an undo has to ask about them again
        store.update(result.snapshot, updatedAtAfter=None)
    if original.exists() and (was := read_json(original)).get("feature") == WORDS:
        from .food_words import redone  # here: it imports this module
        redone(store.root.parent, was)
    elif snap.get("foodWords"):
        from .food_words import wait_again
        wait_again(store.root.parent, snap["foodWords"])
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
    instead = [(x.get("substituteFoodId") or (x.get("substituteFood") or {}).get("id"), (x.get("substituteFood") or {}).get("name")) for l in lines for x in l.get("substitutions") or []]
    if any(l.get("food") for l in lines) or any(i for i, _ in instead):
        foods = {f["id"] for f in client.list_foods()}
        missing += [f"substitute {name!r}" for i, name in instead if i and i not in foods]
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
