"""Does a real Mealie merge foods and units the way Companion expects? Only for an EMPTY, throwaway Mealie: it makes foods and recipes, and merges.

    python -m tests.real_merge http://localhost:9925 <API token of an admin>

``tests/real_mealie.py`` runs it too, for each new release of Mealie. ``check`` raises AssertionError when something is not as merge.py expects, and returns what else it saw. In the normal tests it runs
against the fake one, which proves that the check works and not that Mealie does.

What Companion takes for granted. All of it was seen on a real Mealie v3.33.0 on 2026-12-25, except that a rating stays (this check could not set
one there). The number is the step in
``check`` that proves it:

 1. PUT /api/foods/<id> (and units) with all fields that Mealie gave, one more alias, and without label, createdAt and updatedAt changes only
    the aliases: name, plural, label, description, extras, sizes and "on hand" stay. An alias may be the name of another food that is there.
 2. PUT /api/foods/merge with {"fromFood", "toFood"} (units: {"fromUnit", "toUnit"}) for an id that is not there gives an error and changes nothing.
    So a clear error (4xx, 500) means that nothing was merged; Companion looks all the same.
 3. When that call answers, all of it is done. The first is gone from the list and the second is there, with its aliases as they were.
 4. Each recipe line that used the first has the second, also when both are in one recipe or the first is in it twice. The order of the lines, amounts,
    units, notes, titles, original texts, the lines' referenceIds and the links in the steps are the same, and so is a recipe with only the second. Its rating and its photo key too.
 5. It also works for a locked recipe.
 9. A save of the kept one, and a merge, leave every other food and unit exactly as it was: name, plural, aliases, label, description, extras, sizes, "on
    hand". When foods are merged the units too, and the other way round. Any difference stops all merges until a person has looked.
10. A recipe that is made or edited is in the list of recipes at once, with a new updatedAt. That is how Companion sees, right before the merge, that
    someone else was at work.
11. A recipe that nobody touches is given the same way every time, so that a sum of it from before a restart can be compared.

Not taken for granted, only told, because Companion works either way: whether a recipe's updatedAt changes (6: v3.33.0 leaves it as it was), what happens to a shopping list
that has the first one (7: it follows the merge; if Mealie refuses to merge because of it, step 3 fails), and whether a save with the id that is gone makes the food again (8: not on v3.33.0;
writer.py refuses such a save).

Not checked here: a recipe with a photo, cookbooks and meal plan rules that name the food, a food that is a substitute in a line (Companion refuses to merge that one), a food with a label, several households, a merge that
takes longer than the time limit, and Postgres when this Mealie runs on SQLite.
"""

from __future__ import annotations

import sys
from typing import Any, Callable

from companion import merge
from companion.httpclient import NOT_FOUND, HttpError
from companion.mealie import MealieClient
from companion.same_names import aliases


def _make(client: MealieClient, kind: str, name: str, **more: Any) -> dict:
    return client.http.request("POST", f"/api/{kind}s", body={"name": name, **more}, retry=False)


def _recipe(client: MealieClient, name: str, lines: list[tuple[float, dict | None, dict | None, str]]) -> dict:
    slug = client.http.request("POST", "/api/recipes", body={"name": name}, retry=False)
    refs = [f"0000000{n}-0000-4000-8000-{abs(hash(name)) % 10**12:012d}" for n in range(len(lines))]
    client.patch_recipe(slug, {
        "recipeIngredient": [{"quantity": q, "unit": unit, "food": food, "note": note, "referenceId": ref, "title": None, "originalText": f"{q} {note}"}
                             for (q, unit, food, note), ref in zip(lines, refs)],
        "recipeInstructions": [{"title": "", "summary": "", "text": "Mix all.", "ingredientReferences": [{"referenceId": r} for r in refs]}]})
    return client.get_recipe(slug)


def _all_but(client: MealieClient, *but: dict) -> dict[str, dict]:
    """Every food and unit, but these."""
    return {i["id"]: merge._stable(i) for i in (*client.list_foods(), *client.list_units()) if i["id"] not in {b["id"] for b in but}}


def _shopping_list(client: MealieClient, food: dict) -> str | None:
    try:
        made = client.http.request("POST", "/api/households/shopping/lists", body={"name": "Merge test"}, retry=False)
        client.http.request("POST", "/api/households/shopping/items", retry=False,
                            body={"shoppingListId": made["id"], "foodId": food["id"], "quantity": 3, "note": "for merging", "isFood": True})
        return made["id"]
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            return None
        raise


def check(client: MealieClient) -> list[str]:
    if next(client.iter_recipes(per_page=1), None):
        raise SystemExit("This Mealie has recipes. Only use this on an empty, throwaway one.")
    seen: list[str] = []
    for kind in ("food", "unit"):
        check_kind(client, kind, seen.append)
    return seen


def check_kind(client: MealieClient, kind: str, tell: Callable[[str], None]) -> None:
    """Only for a throwaway Mealie: the caller made sure of that."""
    listed = client.list_foods if kind == "food" else client.list_units
    gone, kept = _make(client, kind, f"zz{kind}s"), _make(client, kind, f"zz{kind}")
    other_food, other_unit = _make(client, "food", f"other for {kind}"), _make(client, "unit", f"another for {kind}")

    def line(q, item, note):
        return (q, other_unit, item, note) if kind == "food" else (q, item, other_food, note)
    both = _recipe(client, f"Both {kind}", [line(2.5, gone, "beaten"), line(0.333, kept, ""), line(1, gone, "again")])
    without = _recipe(client, f"Without {kind}", [line(4, kept, "only this")])
    client.patch_recipe(both["slug"], {"settings": {**both["settings"], "locked": True}})
    both = client.get_recipe(both["id"])
    assert both["settings"]["locked"], both["settings"]
    shopping = _shopping_list(client, gone) if kind == "food" else None
    try:
        client.patch_recipe(without["slug"], {"rating": 4})
    except HttpError:
        pass
    tell(f"{kind}: a rating is {'set, and compared' if client.get_recipe(without['id']).get('rating') == 4 else 'NOT set by this check, so it was not compared'}")

    # 10. A new or edited recipe is in the list at once, with another time.
    stamps = {r["id"]: r["updatedAt"] for r in client.iter_recipes()}
    assert {both["id"], without["id"]} <= stamps.keys(), "10: a recipe that was just made is not in the list"
    client.patch_recipe(without["slug"], {"description": "edited"})
    now = {r["id"]: r["updatedAt"] for r in client.iter_recipes()}
    assert now[without["id"]] != stamps[without["id"]] and now[both["id"]] == stamps[both["id"]], "10: the times in the list of recipes do not show which one was edited"
    without = client.get_recipe(without["id"])
    assert without["updatedAt"] == now[without["id"]], "10: a recipe has another time than in the list"
    # 11. The same recipe, read twice.
    assert merge._recipe_sum(without) == merge._recipe_sum(client.get_recipe(without["id"])), "11: the same recipe, read twice, is not the same"
    rest = _all_but(client, gone, kept)

    # 1. A PUT with all fields and one more alias changes nothing but the aliases.
    before = next(i for i in listed() if i["id"] == kept["id"])
    home = client.current_user().get("householdSlug")
    if kind == "food" and home:
        client.update_item(kind, {**before, "householdsWithIngredientFood": [home]})
        before = next(i for i in listed() if i["id"] == kept["id"])
        tell(f"food: on hand is {'kept' if before.get('householdsWithIngredientFood') == [home] else 'NOT kept'} when it is saved")
    client.update_item(kind, {**before, "aliases": [{"name": gone["name"]}]})
    after = next(i for i in listed() if i["id"] == kept["id"])
    was, now_is = merge._stable({**before, "aliases": None}), merge._stable({**after, "aliases": None})
    assert was == now_is, f"1: a save changed more than the other names: {[(k, was.get(k), now_is.get(k)) for k in {**was, **now_is} if was.get(k) != now_is.get(k)]}"
    assert aliases(after) == [gone["name"]], f"1: the other name was not saved: {after.get('aliases')}"
    assert _all_but(client, gone, kept) == rest, "9: a save changed another food or unit"

    # 2. A merge with a food that is not there is an error, and changes nothing.
    try:
        client.merge_items(kind, "00000000-0000-4000-8000-000000000000", kept["id"])
        tell(f"{kind}: merging one that is not there gives no error")
    except HttpError as exc:
        tell(f"{kind}: merging one that is not there gives {exc.status}")
    found = merge.differences(both, client.get_recipe(both["id"]))
    assert not found, f"2: merging one that is not there changed a recipe: {found}"

    # 3, 4, 5. The merge: the first is gone, and only the food or unit of its lines is different.
    client.merge_items(kind, gone["id"], kept["id"])
    ids = {i["id"] for i in listed()}
    assert gone["id"] not in ids and kept["id"] in ids, "3: after the merge the first is still there, or the second is not"
    merged = client.get_recipe(both["id"])
    found = merge.differences(both, merged, (kind, gone["id"], kept["id"]))
    assert not found, f"4, 5: more than the merge changed in a recipe: {found}"
    found = merge.differences(without, client.get_recipe(without["id"]))
    assert not found, f"4: a recipe without the first changed: {found}"
    assert merge._recipe_sum(without) == merge._recipe_sum(client.get_recipe(without["id"])), "4: a recipe without the first changed"
    assert _all_but(client, gone, kept) == rest, "9: a merge changed another food or unit"
    assert aliases(next(i for i in listed() if i["id"] == kept["id"])) == [gone["name"]], "3: the merge changed the other names of the second"
    # 6 and 7. Only told.
    tell(f"{kind}: a merge {'leaves' if merged['updatedAt'] == both['updatedAt'] else 'changes'} the time a recipe was edited")
    if shopping:
        items = client.http.request("GET", f"/api/households/shopping/lists/{shopping}").get("listItems") or []
        what = [(i.get("foodId"), i.get("quantity"), i.get("note")) for i in items]
        tell("shopping list: the food " + ("follows the merge" if what == [(kept["id"], 3, "for merging")] else f"does NOT follow the merge: {what}"))
    elif kind == "food":
        tell("shopping list: not checked")

    # 8. What a save with the old id does.
    lines = client.get_recipe(without["id"])["recipeIngredient"]
    try:
        client.patch_recipe(without["slug"], {"recipeIngredient": [{**lines[0], kind: gone}]})
        back = gone["name"] in {i["name"] for i in listed()}
        tell(f"{kind}: a save with the id that is gone {'makes it again' if back else 'does not make it again'}")
    except HttpError as exc:
        tell(f"{kind}: a save with the id that is gone gives {exc.status}")


if __name__ == "__main__":
    print("\n".join(check(MealieClient(sys.argv[1], sys.argv[2]))))
