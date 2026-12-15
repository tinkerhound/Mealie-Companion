"""Mealie API client (checked against v3.33.0).

Each method checks the shape of the answer before returning it. A missing key or a wrong
type raises ``HttpError(kind="bad_response")``: the caller must stop writing rather than
act on data it does not understand (BRIEF: "Never write after an unexpected response").

Only methods that change nothing, or are safe to repeat, retry automatically.
Creating a food or a tag is never retried blindly: the answer may have been lost after
Mealie already created it, so the caller looks it up again on the next cycle instead.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterator

from .httpclient import BAD_RESPONSE, HttpError, JsonClient, path_part

PAGE_SIZE = 100


def _check(data: Any, kind: type, keys: tuple[str, ...], what: str) -> Any:
    if not isinstance(data, kind):
        raise HttpError(BAD_RESPONSE, f"{what}: expected {kind.__name__}, got {type(data).__name__}")
    if keys:
        missing = [k for k in keys if k not in data]
        if missing:
            raise HttpError(BAD_RESPONSE, f"{what}: missing {', '.join(missing)}")
    return data


RECIPE_KEYS = ("id", "slug", "name", "updatedAt", "createdAt", "recipeIngredient",
               "recipeInstructions", "tags", "extras", "settings", "userId", "householdId")
SUMMARY_KEYS = ("id", "slug", "name", "createdAt", "updatedAt")


def check_recipe(data: Any, what: str = "recipe") -> dict:
    _check(data, dict, RECIPE_KEYS, what)
    for key in ("recipeIngredient", "recipeInstructions", "tags"):
        _check(data[key], list, (), f"{what} {key}")
    _check(data["extras"] if data["extras"] is not None else {}, dict, (), f"{what} extras")
    return data


class MealieClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 30, retries: int = 3,
                 backoff: float = 2.0, sleep: Callable[[float], None] = time.sleep):
        self.http = JsonClient(base_url, {"Authorization": f"Bearer {token}"},
                               timeout=timeout, retries=retries, backoff=backoff, sleep=sleep)

    def __repr__(self) -> str:
        return f"MealieClient({self.http.base_url!r})"

    # --- instance and token ---------------------------------------------------------

    def about(self) -> dict:
        return _check(self.http.request("GET", "/api/app/about"), dict, ("version",), "about")

    def current_user(self) -> dict:
        """The token's user. Holds personal data and token names: never log it whole."""
        return _check(self.http.request("GET", "/api/users/self"), dict,
                      ("id", "username", "admin", "groupId", "householdId"), "current user")

    # --- recipes --------------------------------------------------------------------

    def iter_recipes(self, *, created_after: str | None = None,
                     per_page: int = PAGE_SIZE) -> Iterator[dict]:
        """Recipe summaries (no ingredients or extras), oldest first.

        ``created_after`` is an ISO time as Mealie stores it (UTC, no zone).
        """
        params: dict[str, Any] = {"orderBy": "createdAt", "orderDirection": "asc", "perPage": per_page}
        if created_after:
            params["queryFilter"] = f'createdAt > "{created_after}"'
        yield from self._pages("/api/recipes", params, SUMMARY_KEYS, "recipe list")

    def newest_created_at(self) -> str | None:
        """``createdAt`` of the newest recipe, as Mealie stores it; None for an empty library.

        Used as the first cutoff: it comes from Mealie's own clock, so no time zone or
        clock difference between the two containers can shift it.
        """
        data = self.http.request("GET", "/api/recipes", params={
            "orderBy": "createdAt", "orderDirection": "desc", "perPage": 1, "page": 1})
        _check(data, dict, ("items",), "recipe list")
        _check(data["items"], list, (), "recipe list items")
        if not data["items"]:
            return None
        item = _check(data["items"][0], dict, SUMMARY_KEYS, "recipe list item")
        if not isinstance(item["createdAt"], str) or not item["createdAt"]:
            raise HttpError(BAD_RESPONSE, "recipe list item: createdAt is not a time")
        return item["createdAt"]

    def get_recipe(self, slug_or_id: str) -> dict:
        data = self.http.request("GET", f"/api/recipes/{path_part(slug_or_id)}")
        return check_recipe(data)

    def patch_recipe(self, slug: str, changes: dict) -> dict:
        """PATCH top-level fields. Each field sent replaces the stored one whole.

        Safe to retry: sending the same full fields twice gives the same recipe.
        """
        if not changes:
            raise ValueError("nothing to patch")
        data = self.http.request("PATCH", f"/api/recipes/{path_part(slug)}", body=changes, retry=True)
        return check_recipe(data, "patched recipe")

    # --- parser ---------------------------------------------------------------------

    def parse_ingredients(self, lines: list[str], parser: str) -> list[dict]:
        """Parse lines with Mealie's parser. Writes nothing in Mealie, so it may retry."""
        if not lines:
            return []
        data = self.http.request("POST", "/api/parser/ingredients",
                                 body={"parser": parser, "ingredients": lines}, retry=True,
                                 timeout=max(self.http.timeout, 120) if parser == "openai" else None)
        _check(data, list, (), "parser answer")
        if len(data) != len(lines):
            raise HttpError(BAD_RESPONSE, f"parser answer: sent {len(lines)} lines, got {len(data)}")
        for i, item in enumerate(data):
            _check(item, dict, ("ingredient", "confidence"), f"parser answer line {i + 1}")
            _check(item["ingredient"], dict, ("quantity", "unit", "food", "note"), f"parser answer line {i + 1}")
            _check(item["confidence"], dict, (), f"parser answer line {i + 1} confidence")
        return data

    # --- foods, units, tags ---------------------------------------------------------

    def list_foods(self) -> list[dict]:
        return list(self._pages("/api/foods", {"perPage": PAGE_SIZE, "orderBy": "name"}, ("id", "name"), "food list"))

    def list_units(self) -> list[dict]:
        return list(self._pages("/api/units", {"perPage": PAGE_SIZE, "orderBy": "name"}, ("id", "name"), "unit list"))

    def list_tags(self) -> list[dict]:
        return list(self._pages("/api/organizers/tags", {"perPage": PAGE_SIZE, "orderBy": "name"},
                                ("id", "name", "slug"), "tag list"))

    def list_categories(self) -> list[dict]:
        return list(self._pages("/api/organizers/categories", {"perPage": PAGE_SIZE, "orderBy": "name"},
                                ("id", "name", "slug"), "category list"))

    def create_food(self, name: str, plural_name: str | None = None) -> dict:
        body: dict[str, Any] = {"name": name}
        if plural_name:
            body["pluralName"] = plural_name
        data = self.http.request("POST", "/api/foods", body=body, retry=False)
        return _check(data, dict, ("id", "name"), "created food")

    def create_category(self, name: str) -> dict:
        data = self.http.request("POST", "/api/organizers/categories", body={"name": name}, retry=False)
        return _check(data, dict, ("id", "name", "slug"), "created category")

    def create_tag(self, name: str) -> dict:
        data = self.http.request("POST", "/api/organizers/tags", body={"name": name}, retry=False)
        return _check(data, dict, ("id", "name", "slug"), "created tag")

    def delete_tag(self, tag_id: str) -> None:
        """Mealie also takes it off every recipe: check first that none uses it."""
        self.http.request("DELETE", f"/api/organizers/tags/{path_part(tag_id)}", retry=True)

    def delete_category(self, category_id: str) -> None:
        self.http.request("DELETE", f"/api/organizers/categories/{path_part(category_id)}", retry=True)

    # --- helpers --------------------------------------------------------------------

    def _pages(self, path: str, params: dict, keys: tuple[str, ...], what: str) -> Iterator[dict]:
        page = 1
        while True:
            data = self.http.request("GET", path, params={**params, "page": page})
            _check(data, dict, ("items", "total_pages"), what)
            _check(data["items"], list, (), f"{what} items")
            for item in data["items"]:
                yield _check(item, dict, keys, f"{what} item")
            if page >= int(data["total_pages"] or 0) or not data["items"]:
                return
            page += 1
            if page > 10_000:  # a broken server must not keep us looping
                raise HttpError(BAD_RESPONSE, f"{what}: more than 10000 pages")
