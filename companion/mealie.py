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
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

from .httpclient import BAD_RESPONSE, HttpError, JsonClient, path_part

PAGE_SIZE = 100
BACKUP_TIMEOUT = 600  # a full backup of a large server takes minutes
MERGE_TIMEOUT = 120  # a food in very many recipes
SCRAPE_TIMEOUT = 90  # Mealie tries a slow web site a few times before it gives up
IMPORT_TIMEOUT = 15 * 60  # the AI in Mealie reads every page
FETCH_TOTAL = 35 * 60  # a whole backup file; backup_check stops after 30 minutes itself, unless the answer stalls in a way it can't see
LIST_WAITS = 10  # one page of a list may take this many times the client's timeout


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


def same_stamp(value: Any) -> Any:
    """``updatedAt`` in one spelling. Mealie writes the same time as "...Z" in a recipe and as
    "...+00:00" in the recipe list; compared as text, every recipe would look freshly edited."""
    return value[:-6] + "Z" if isinstance(value, str) and value.endswith("+00:00") else value


def check_recipe(data: Any, what: str = "recipe") -> dict:
    _check(data, dict, RECIPE_KEYS, what)
    for key in ("recipeIngredient", "recipeInstructions", "tags"):
        _check(data[key], list, (), f"{what} {key}")
    _check(data["extras"] if data["extras"] is not None else {}, dict, (), f"{what} extras")
    data["updatedAt"] = same_stamp(data["updatedAt"])
    return data


def sign_in(base_url: str, username: str, password: str, *, visitor: str = "", timeout: float = 15) -> tuple[str, int]:
    """Sign a person in with their Mealie account: (session token, seconds it is valid).

    Never retried: Mealie locks an account after 5 wrong passwords. 401 = wrong name or password
    (or a single sign-on account), 423 = locked. ``visitor`` is who is really signing in, so
    Mealie logs that address and not Companion's. Don't log or show the text of an error from here.
    """
    http = JsonClient(base_url, {"X-Forwarded-For": visitor} if visitor else None, timeout=timeout, retries=0)
    return _session(http.request("POST", "/api/auth/token", form={"username": username, "password": password}))


def renew_sign_in(base_url: str, token: str, *, timeout: float = 15) -> tuple[str, int]:
    """A new session token for one that still works: (token, seconds it is valid). The old one works until its
    own end. 401 = it has ended, the person is gone, or their password was changed since."""
    http = JsonClient(base_url, {"Authorization": f"Bearer {token}"}, timeout=timeout, retries=0)
    return _session(http.request("POST", "/api/auth/refresh"))


def _session(answer: Any) -> tuple[str, int]:
    data = _check(answer, dict, ("access_token",), "sign-in answer")
    seconds = data.get("expires_in")
    if not isinstance(data["access_token"], str) or not data["access_token"]:
        raise HttpError(BAD_RESPONSE, "sign-in answer: no token")
    return data["access_token"], seconds if isinstance(seconds, int) and seconds > 0 else 24 * 3600


class LeaveAlone(NamedTuple):
    """The tags that keep Companion away from a recipe; "" = no such tag. The first one a recipe has is the one that counts."""

    tag: str = ""  # LEAVE_ALONE_TAG
    archive: str = ""  # ARCHIVE_TAG


class MealieClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 30, retries: int = 3,
                 backoff: float = 2.0, sleep: Callable[[float], None] | None = None, leave_alone: LeaveAlone = LeaveAlone()):
        self.leave_alone = leave_alone  # LEAVE_ALONE_TAG, ARCHIVE_TAG: writer.apply_change refuses recipes with it
        self.outside: Callable[[dict], bool] | None = None  # ONLY_TAG, ONLY_USERS: only the service sets it, not what a person presses
        self.dry_features: frozenset[str] = frozenset()  # DRY_RUN_PARTS: also only for the service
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

    def create_api_token(self, name: str) -> dict:
        """A long-lived token for the signed-in user. Mealie shows it only this once."""
        data = self.http.request("POST", "/api/users/api-tokens", body={"name": name}, retry=False)
        _check(data, dict, ("token",), "created API token")
        if not isinstance(data["token"], str) or not data["token"]:
            raise HttpError(BAD_RESPONSE, "created API token: no token")
        return data

    def delete_api_token(self, token_id: int) -> None:
        self.http.request("DELETE", f"/api/users/api-tokens/{path_part(str(token_id))}", retry=False)

    def list_people(self) -> list[dict[str, str]]:
        """Everyone in this Mealie group: id and name. Any signed-in user may ask. A plain list or in pages, by version."""
        path, what = "/api/groups/members", "list of people"
        data = self.http.request("GET", path, params={"perPage": PAGE_SIZE, "page": 1}, total=LIST_WAITS * self.http.timeout)
        items = data if isinstance(data, list) else self._pages(path, {"perPage": PAGE_SIZE}, ("id",), what)
        items = list(items)
        names = [str(_check(p, dict, ("id",), what).get("fullName") or p.get("username") or "?") for p in items]
        return [{"id": str(p["id"]).lower(), "name": f"{name} ({p['username']})" if names.count(name) > 1 and p.get("username") else name}
                for p, name in zip(items, names)]

    # --- backups (admins only) ------------------------------------------------------

    def list_backups(self) -> list[dict]:
        """Mealie's backup files, newest first: name, date, size."""
        data = _check(self.http.request("GET", "/api/admin/backups"), dict, ("imports",), "backup list")
        _check(data["imports"], list, (), "backup list")
        for item in data["imports"]:
            _check(item, dict, ("name", "date", "size"), "backup list item")
            _check(item["name"], str, (), "backup name")
            item["size"] = str(item["size"])
        return data["imports"]

    def create_backup(self) -> None:
        """Make a full backup. Never retried: it may still be running."""
        self.http.request("POST", "/api/admin/backups", retry=False, timeout=max(self.http.timeout, BACKUP_TIMEOUT))

    def fetch_backup(self, name: str, take: Callable[[Any], Any]) -> Any:
        """Read a backup file; ``take`` gets the open answer. Mealie gives a token for it, which is good for 30 minutes."""
        data = _check(self.http.request("GET", f"/api/admin/backups/{path_part(name)}"), dict, ("fileToken",), "backup token")
        _check(data["fileToken"], str, (), "backup token")
        return self.http.fetch("/api/utils/download", take, params={"token": data["fileToken"]}, total=FETCH_TOTAL)

    def delete_backup(self, name: str) -> None:
        self.http.request("DELETE", f"/api/admin/backups/{path_part(name)}", retry=False)

    # --- recipes --------------------------------------------------------------------

    def iter_recipes(self, *, created_after: str | None = None,
                     per_page: int = PAGE_SIZE) -> Iterator[dict]:
        """Recipe summaries (no ingredients or extras), oldest first.

        ``created_after`` is an ISO time as Mealie stores it (UTC, no zone).
        """
        params: dict[str, Any] = {"orderBy": "createdAt", "orderDirection": "asc", "perPage": per_page}
        if created_after:
            params["queryFilter"] = f'createdAt > "{created_after}"'
        for item in self._pages("/api/recipes", params, SUMMARY_KEYS, "recipe list"):
            yield {**item, "updatedAt": same_stamp(item["updatedAt"])}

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

    def patch_recipe(self, slug: str, changes: dict, *, before_retry: Callable[[], dict | None] | None = None) -> dict:
        """PATCH top-level fields. Each field sent replaces the stored one whole.

        Tried again only with ``before_retry``, which must read the recipe first: someone may have
        edited it since, and sending the same fields again would wipe that edit.
        """
        if not changes:
            raise ValueError("nothing to patch")
        data = self.http.request("PATCH", f"/api/recipes/{path_part(slug)}", body=changes,
                                 retry=before_retry is not None, before_retry=before_retry)
        return check_recipe(data, "patched recipe")

    # --- copies and cookbooks (Easy to follow) ----------------------------------------

    def duplicate_recipe(self, slug: str, name: str) -> dict:
        """A copy made by Mealie: new ids, the picture comes along. Never retried: it would make two."""
        data = self.http.request("POST", f"/api/recipes/{path_part(slug)}/duplicate", body={"name": name}, retry=False)
        return check_recipe(data, "duplicated recipe")

    def delete_recipe(self, slug: str) -> None:
        self.http.request("DELETE", f"/api/recipes/{path_part(slug)}", retry=False)

    def search_recipes(self, text: str, limit: int = 20) -> list[dict]:
        data = self.http.request("GET", "/api/recipes", params={"search": text, "perPage": limit, "page": 1})
        _check(data, dict, ("items",), "recipe search")
        _check(data["items"], list, (), "recipe search items")
        return [_check(item, dict, SUMMARY_KEYS, "recipe search item") for item in data["items"]]

    def list_cookbooks(self) -> list[dict]:
        return list(self._pages("/api/households/cookbooks", {"perPage": PAGE_SIZE}, ("id", "name"), "cookbook list"))

    def create_cookbook(self, name: str, query_filter: str) -> dict:
        data = self.http.request("POST", "/api/households/cookbooks",
                                 body={"name": name, "queryFilterString": query_filter, "public": False}, retry=False)
        return _check(data, dict, ("id", "name"), "created cookbook")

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

    # --- a recipe's web page ----------------------------------------------------------

    def scrape_page(self, url: str) -> dict | None:
        """The recipe data (schema.org) that a web page publishes, as it is; None when Mealie finds none.

        A POST that stores nothing (Mealie's own "test" of its importer), so it is also fine in a dry run. But Mealie visits
        that web site for it: only call it for one recipe at a time, and never again by itself. Not retried.
        """
        data = self.http.request("POST", "/api/recipes/test-scrape-url", body={"url": url, "useOpenAI": False}, retry=False,
                                 timeout=max(self.http.timeout, SCRAPE_TIMEOUT))
        if isinstance(data, str):  # a sentence that says it did not work
            return None
        return _check(data, dict, (), "page data")

    # --- a recipe's photo ---------------------------------------------------------------

    def add_photo(self, slug: str, url: str) -> None:
        """Mealie downloads this picture and makes it the recipe's photo, also over one that is there. Only for
        writer.add_photo, which looks first. Never retried. The answer says nothing: read the recipe again."""
        self.http.request("POST", f"/api/recipes/{path_part(slug)}/image", retry=False, timeout=max(self.http.timeout, SCRAPE_TIMEOUT),
                          body={"url": url, "includeTags": False, "includeCategories": False})

    def delete_photo(self, slug: str) -> None:
        """Only for writer.undo, which makes sure whose photo it is."""
        self.http.request("DELETE", f"/api/recipes/{path_part(slug)}/image", retry=False)

    # --- recipes from files --------------------------------------------------------------

    def create_from_files(self, images: list[tuple[str, str, Path]], documents: list[tuple[str, str, Path]], *, new_organizers: bool) -> str:
        """Mealie's own AI makes ONE recipe of all these files, (name, type, path) each, and gives its address. The first image becomes the
        picture. Only for web/import_page.py. Never retried: it would make two. After an error 400 there is no recipe; without a clear
        answer there may be one. Older versions of Mealie don't have this (404 or 405)."""
        data = self.http.send_files("/api/recipes/create/ai", {"createNewOrganizers": "true" if new_organizers else "false"},
                                    [("images", *f) for f in images] + [("documents", *f) for f in documents], total=IMPORT_TIMEOUT)
        if not isinstance(data, str) or not data or "/" in data:
            raise HttpError(BAD_RESPONSE, "recipe from files: no address")
        return data

    # --- foods, units, tags ---------------------------------------------------------

    def list_foods(self) -> list[dict]:
        return list(self._pages("/api/foods", {"perPage": PAGE_SIZE, "orderBy": "name"}, ("id", "name"), "food list"))

    def list_units(self) -> list[dict]:
        return list(self._pages("/api/units", {"perPage": PAGE_SIZE, "orderBy": "name"}, ("id", "name"), "unit list"))

    def list_labels(self) -> list[dict]:
        """The labels that sort a shopping list by shop shelf. They belong to the group."""
        return list(self._pages("/api/groups/labels", {"perPage": PAGE_SIZE, "orderBy": "name"}, ("id", "name"), "label list"))

    def get_item(self, kind: str, item_id: str) -> dict:
        """One food or unit ("food", "unit"), as it is now."""
        return _check(self.http.request("GET", f"/api/{kind}s/{path_part(item_id)}"), dict, ("id", "name", "aliases"), kind)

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

    def update_item(self, kind: str, item: dict) -> dict:
        """Save this food or unit ("food", "unit") as it is here. Mealie replaces all of it, so ``item`` is what Mealie gave, with the
        change in it. Only for merge.py, which gives the one that is kept its aliases, and web/blanks_page.py, which fills in what is
        empty. Never retried."""
        body = {k: v for k, v in item.items() if k not in ("label", "createdAt", "updatedAt")}
        data = self.http.request("PUT", f"/api/{kind}s/{path_part(item['id'])}", body=body, retry=False)
        return _check(data, dict, ("id", "name", "aliases"), f"saved {kind}")

    def merge_items(self, kind: str, from_id: str, to_id: str) -> None:
        """Mealie puts the second in all recipes that use the first, and deletes the first. **It can't be undone.** Only for
        merge.py. Never retried. The answer says little: look at the list and the recipes again."""
        big = kind.title()
        self.http.request("PUT", f"/api/{kind}s/merge", body={f"from{big}": from_id, f"to{big}": to_id}, retry=False,
                          timeout=max(self.http.timeout, MERGE_TIMEOUT))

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
            data = self.http.request("GET", path, params={**params, "page": page}, total=LIST_WAITS * self.http.timeout)
            _check(data, dict, ("items", "total_pages"), what)
            _check(data["items"], list, (), f"{what} items")
            for item in data["items"]:
                yield _check(item, dict, keys, f"{what} item")
            if page >= int(data["total_pages"] or 0) or not data["items"]:
                return
            page += 1
            if page > 10_000:  # a broken server must not keep us looping
                raise HttpError(BAD_RESPONSE, f"{what}: more than 10000 pages")
