"""A fake Mealie for offline tests.

It copies the behaviours of Mealie v3.33.0 that matter to Companion (see BRIEF.md):
- PATCH replaces each top-level field sent, whole; other fields are untouched.
- A food or unit sent in an ingredient without a known id is *created* by the save.
- ``extras`` values are stored as strings.
- ``updatedAt`` changes on every save. The same time is written "...Z" in a recipe and "...+00:00" in
  the recipe list (seen on v3.33.0).
- A non-owner cannot edit a locked recipe (403).
- Recipe lists are summaries without ingredients or extras.
- Duplicating a recipe gives new ids, delete removes it, ``search`` matches names, cookbooks are kept as sent.
- "test-scrape-url" answers with the recipe data a web page publishes (``pages``, by address), or with a sentence as plain
  text when there is no recipe on it. It stores nothing.
- A photo: POST .../image with an address "downloads" it and gives the recipe a new ``image`` key, also over a photo that is there; DELETE
  takes it away. Both count as a save, and the answer says nothing. ``bad_images``: addresses that are no picture (400).
- Merging two foods (or units): every recipe line that used the first now has the second, the first is gone, nothing else changes.
  Mealie v3.33.0 does it like that (tests/real_merge.py). ``merge_touches``: the recipes get a new ``updatedAt`` too (v3.33.0 does not);
  ``merge_does``: something else happens instead (a function that gets the first and the second). A PUT of a food or unit replaces
  all of it: what is not sent is empty after it. ``put_does``: a function that gets it after the save.
- Recipes from files (.../create/ai): one recipe of everything in the call, named after the text "name=..." in its first file, and the answer is only its
  address. ``old``: a Mealie from before that (405). ``during_import``: called while its AI is busy, before the recipe is there.
- A wrong token gets 401 on everything except /api/app/about.
- Signing in: 5 wrong passwords lock an account (423), and only a good sign-in sets the count
  back. Username or email, capitals don't matter. Accounts with single sign-on get 401.

Faults can be queued per request: a status code, a delay, a broken body, a redirect,
or a dropped connection. Every request is recorded in ``requests``.
"""

from __future__ import annotations

import base64
import copy
import email
import io
import json
import re
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from companion.writer import slugify

TOKEN = "fake-good-token"
TINY_PHOTO = base64.b64decode("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA")  # a real webp of one pixel
SUMMARY_FIELDS = ("id", "userId", "householdId", "groupId", "name", "slug", "image", "recipeServings",
                  "recipeYieldQuantity", "recipeYield", "description", "recipeCategory", "tags", "tools",
                  "rating", "orgURL", "dateAdded", "dateUpdated", "createdAt", "updatedAt")


def _summary(recipe: dict) -> dict:
    out = {k: recipe[k] for k in SUMMARY_FIELDS}
    for key in ("createdAt", "updatedAt"):
        out[key] = re.sub(r"Z$", "+00:00", out[key])
    return out


def backup_zip(recipes=3, *, leave_out=(), database=None, more=b"") -> bytes:
    """A backup as Mealie makes them: not compressed. ``leave_out``: files or tables; ``database``: other bytes for database.json."""
    tables = {"alembic_version": [{"version_num": "abc123"}], "recipes": [{"id": n} for n in range(recipes)], "users": [{"password": "hash"}]}
    files = {"database.json": database if database is not None else json.dumps({k: v for k, v in tables.items() if k not in leave_out}).encode(),
             "data/recipes/1/images/original.webp": b"PHOTO" * 100 + more}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, raw in files.items():
            if name.split("/")[0] not in leave_out:
                z.writestr(name, raw)
    return out.getvalue()


def new_id() -> str:
    return str(uuid.uuid4())


class FakeMealie:
    def __init__(self, version: str = "v3.33.0"):
        self.hung_up = 0  # answers that dripped until the client had enough
        self.version = version
        self.token = TOKEN
        self.group_id = new_id()
        self.household_id = new_id()
        self.user = {"id": new_id(), "username": "companion", "fullName": "Companion", "email": "c@example.test",
                     "admin": False, "groupId": self.group_id, "groupSlug": "home", "householdId": self.household_id,
                     "tokens": [{"name": "secret-token-name"}]}
        self.people: list[dict] = []  # {"user", "password", "wrong", "sso"}: see add_person
        self.plain_lists = False  # the group's people as a plain list, as another Mealie version may give it
        self.tokens: dict[str, dict] = {}  # session and API tokens made here -> the user
        self.api_tokens: dict[int, tuple[str, str]] = {}  # id -> (token, name)
        self.backups: list[dict] = []
        self._backup_number = 0
        self.backup_file: bytes = backup_zip()  # what every backup holds when it is fetched
        self.backup_says: dict[str, str | None] = {}  # other headers for that answer; None = not sent
        self.during_download = lambda: None  # called when half of it is sent
        self.file_tokens: dict[str, str] = {}
        self.recipes: dict[str, dict] = {}  # by slug
        self.foods: list[dict] = []
        self.units: list[dict] = []
        self.labels: list[dict] = []
        self.tags: list[dict] = []
        self.categories: list[dict] = []
        self.cookbooks: list[dict] = []
        self.faults: list[tuple[str, str, object]] = []  # (method, path prefix, action)
        self.requests: list[dict] = []
        self.pictures: dict[str, bytes] = {}  # user id -> profile.webp; no sign-in needed, as in Mealie
        self.recipe_photos: dict[str, bytes] = {}  # recipe id -> its photo
        self.bad_images: set[str] = set()
        self.parse_results: dict[str, dict] = {}  # line -> ParsedIngredient override
        self.pages: dict[str, object] = {}  # web address -> its schema.org recipe data, whatever the site made of it
        self.patch_mutator = None  # callable(recipe) run after a PATCH: simulates a wrong save
        self.merge_touches = False
        self.old = False
        self.during_import = lambda: None
        self.merge_does = None
        self.put_does = None
        self.merges: list[tuple[str, str, str]] = []  # (kind, name of the first, name of the second) that were really done
        self._clock = datetime(2026, 12, 13, 12, 0, 0)
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    # --- lifecycle --------------------------------------------------------------------

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeMealie":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # --- data helpers -----------------------------------------------------------------

    def now(self) -> str:
        self._clock += timedelta(seconds=1)
        return self._clock.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def add_person(self, username, password, *, admin=False, group_id=None, sso=False, user=None) -> dict:
        user = user or {"id": new_id(), "username": username, "fullName": username.title(),
                        "email": f"{username}@example.test", "admin": admin, "groupId": group_id or self.group_id,
                        "groupSlug": "home", "householdId": self.household_id, "tokens": []}
        self.people.append({"user": user, "password": password, "wrong": 0, "sso": sso})
        return user

    def _sign_in(self, form):
        name = form.get("username", "").lower()
        p = next((p for p in self.people if name in (p["user"]["username"].lower(), p["user"]["email"].lower())), None)
        if p is None or p["sso"]:
            return 401, {"detail": "Unauthorized"}
        if p["wrong"] >= 5:
            return 423, {"detail": "User is locked out"}
        if form.get("password") != p["password"]:
            p["wrong"] += 1
            return 401, {"detail": "Unauthorized"}
        p["wrong"] = 0
        token = f"session-{new_id()}"
        self.tokens[token] = p["user"]
        return 200, {"access_token": token, "token_type": "bearer", "expires_in": 48 * 3600}

    def add_unit(self, name, plural=None, abbreviation="", aliases=(), standard=None) -> dict:
        unit = {"id": new_id(), "name": name, "pluralName": plural, "abbreviation": abbreviation,
                "pluralAbbreviation": "", "useAbbreviation": False, "fraction": True, "description": "",
                "extras": {}, "aliases": [{"name": a} for a in aliases],
                "standardQuantity": standard[0] if standard else None,
                "standardUnit": standard[1] if standard else None, "createdAt": self.now()}
        self.units.append(unit)
        return unit

    def add_food(self, name, plural=None, aliases=()) -> dict:
        food = {"id": new_id(), "name": name, "pluralName": plural, "description": "", "extras": {},
                "labelId": None, "aliases": [{"name": a} for a in aliases], "label": None, "createdAt": self.now()}
        self.foods.append(food)
        return food

    def add_label(self, name) -> dict:
        label = {"id": new_id(), "groupId": self.group_id, "name": name, "color": "#959595"}
        self.labels.append(label)
        return label

    def add_tag(self, name) -> dict:
        tag = {"id": new_id(), "groupId": self.group_id, "name": name,
               "slug": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")}
        self.tags.append(tag)
        return tag

    def add_category(self, name) -> dict:
        cat = {"id": new_id(), "groupId": self.group_id, "name": name,
               "slug": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")}
        self.categories.append(cat)
        return cat

    def add_recipe(self, name, lines=(), *, owner=None, locked=False, steps=(), extras=None) -> dict:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        stamp = self.now()
        recipe = {
            "id": new_id(), "userId": owner or self.user["id"], "householdId": self.household_id,
            "groupId": self.group_id, "name": name, "slug": slug, "image": None, "recipeServings": 4,
            "recipeYieldQuantity": 0, "recipeYield": "", "description": "", "recipeCategory": [], "tags": [],
            "tools": [], "rating": None, "orgURL": None, "dateAdded": stamp[:10], "dateUpdated": stamp,
            "createdAt": stamp, "updatedAt": stamp,
            "recipeIngredient": [self.text_line(t) for t in lines],
            "recipeInstructions": [{"id": new_id(), "title": "", "summary": "", "text": s,
                                    "ingredientReferences": [], "noteReferences": [], "durationSeconds": None}
                                   for s in steps],
            "nutrition": None, "settings": {"public": False, "showNutrition": False, "showAssets": False,
                                            "landscapeView": False, "disableComments": True, "locked": locked},
            "assets": [], "notes": [], "extras": {k: str(v) for k, v in (extras or {}).items()}, "comments": [],
        }
        self.recipes[slug] = recipe
        return copy.deepcopy(recipe)

    @staticmethod
    def text_line(text: str, title: str | None = None) -> dict:
        return {"quantity": 0, "unit": None, "food": None, "referencedRecipe": None, "note": text,
                "display": text, "title": title, "originalText": None, "substitutions": [],
                "referenceId": new_id()}

    def fail_next(self, method: str, path_prefix: str, action: object, times: int = 1) -> None:
        """Queue a fault: int status, ("delay", s), ("body", bytes), ("redirect", url), "drop", "lost"."""
        for _ in range(times):
            self.faults.append((method.upper(), path_prefix, action))

    def count(self, method: str, path_prefix: str = "") -> int:
        return sum(1 for r in self.requests if r["method"] == method and r["path"].startswith(path_prefix))

    # --- request handling -------------------------------------------------------------

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # keep test output quiet
                pass

            def _go(self):
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                if self.headers.get("Content-Type") == "application/x-www-form-urlencoded":
                    body = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                elif (self.headers.get("Content-Type") or "").startswith("multipart/form-data"):
                    form = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw).get_payload()
                    named = [(p.get_param("name", header="Content-Disposition"), p.get_filename(), p.get_content_type(), p.get_payload(decode=True)) for p in form]
                    body = {"fields": {n: v.decode() for n, f, _, v in named if f is None}, "files": [x for x in named if x[1] is not None]}
                else:
                    body = json.loads(raw) if raw else None
                with fake._lock:
                    fake.requests.append({"method": self.command, "path": parts.path, "query": parts.query,
                                          "auth": self.headers.get("Authorization"), "body": body,
                                          "for": self.headers.get("X-Forwarded-For")})
                    fault = None
                    for i, (m, prefix, action) in enumerate(fake.faults):
                        if m == self.command and parts.path.startswith(prefix):
                            fault = fake.faults.pop(i)[2]
                            break
                if fault == "lost":  # done, but the answer never arrives
                    with fake._lock:
                        fake.route(self.command, parts.path, parse_qs(parts.query),
                                   self.headers.get("Authorization"), body)
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                if fault == "drip":  # done, but the answer comes in a byte now and then, without an end
                    with fake._lock:
                        fake.route(self.command, parts.path, parse_qs(parts.query),
                                   self.headers.get("Authorization"), body)
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Length", "9999")
                    self.end_headers()
                    try:
                        for _ in range(200):
                            self.wfile.write(b" ")
                            time.sleep(0.05)
                    except OSError:  # the other side hung up
                        fake.hung_up += 1
                    return
                if fault is not None:
                    if fault == "drop":
                        self.close_connection = True
                        self.connection.shutdown(2)
                        return
                    if isinstance(fault, int):
                        return self._send(fault, {"detail": f"fake error {fault}"})
                    kind, value = fault
                    if kind == "delay":
                        time.sleep(value)
                    elif kind == "answer":
                        return self._send(*value)
                    elif kind == "body":
                        return self._send_raw(200, value)
                    elif kind == "redirect":
                        self.send_response(302)
                        self.send_header("Location", value)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    elif kind == "retry_after":
                        self.send_response(429)
                        self.send_header("Retry-After", str(value))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                if parts.path == "/api/recipes/create/ai":
                    fake.during_import()
                if parts.path == "/api/utils/download":
                    return self._download(parse_qs(parts.query).get("token", [""])[0])
                with fake._lock:
                    status, payload = fake.route(self.command, parts.path, parse_qs(parts.query),
                                                 self.headers.get("Authorization"), body)
                self._send(status, payload)

            def _download(self, token):
                if token not in fake.file_tokens:
                    return self._send(400, {"detail": f"bad token {token}"})
                raw = fake.backup_file
                self.send_response(200)
                for name, value in {"Content-Type": "application/octet-stream", "Content-Length": str(len(raw)), **fake.backup_says}.items():
                    if value is not None:
                        self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw[:len(raw) // 2])
                self.wfile.flush()
                fake.during_download()
                self.wfile.write(raw[len(raw) // 2:])
                self.close_connection = True

            def _send(self, status, payload):
                self._send_raw(status, payload if isinstance(payload, bytes) else
                               json.dumps(payload).encode() if payload is not None else b"")

            def _send_raw(self, status, data: bytes):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _go

        return Handler

    def route(self, method, path, query, auth, body):
        if method == "GET" and path == "/api/app/about":
            return 200, {"production": True, "version": self.version}
        if method == "POST" and path == "/api/auth/token":
            return self._sign_in(body or {})
        m = re.fullmatch(r"/api/media/users/([^/]+)/profile\.webp", path)
        if m and method == "GET":
            return (200, self.pictures[m.group(1)]) if m.group(1) in self.pictures else (404, {"detail": "not found"})
        m = re.fullmatch(r"/api/media/recipes/([^/]+)/images/min-original\.webp", path)
        if m and method == "GET":
            return (200, self.recipe_photos[m.group(1)]) if m.group(1) in self.recipe_photos else (404, {"detail": "not found"})
        token = (auth or "").removeprefix("Bearer ")
        user = self.user if token == self.token else self.tokens.get(token)
        if user is None:
            return 401, {"detail": "Unauthorized"}
        q = {k: v[0] for k, v in query.items()}

        m = re.fullmatch(r"/api/recipes/([^/]+)/duplicate", path)
        if m and method == "POST":
            recipe = self._find_recipe(unquote(m.group(1)))
            return (404, {"detail": "not found"}) if recipe is None else (201, self._duplicate(recipe, body or {}))
        m = re.fullmatch(r"/api/recipes/([^/]+)/image", path)
        if m and method in ("POST", "DELETE"):
            recipe = self._find_recipe(unquote(m.group(1)))
            return (404, {"detail": "not found"}) if recipe is None else self._photo(recipe, method, body or {})
        if path == "/api/households/cookbooks":
            if method == "GET":
                return 200, self._page(copy.deepcopy(self.cookbooks), q)
            if method == "POST":
                book = {"id": new_id(), "householdId": self.household_id, **body}
                self.cookbooks.append(book)
                return 201, copy.deepcopy(book)

        if method == "GET" and path == "/api/users/self":
            return 200, copy.deepcopy(user)
        if method == "GET" and path == "/api/groups/members":
            some = [{k: p[k] for k in ("id", "username", "fullName")} for p in {p["id"]: p for p in (self.user, *(p["user"] for p in self.people))}.values()]
            return 200, some if self.plain_lists else self._page(some, q)
        if method == "POST" and path == "/api/auth/refresh":  # the old one keeps working until its end, as in Mealie
            fresh = f"session-{new_id()}"
            self.tokens[fresh] = user
            return 200, {"access_token": fresh, "token_type": "bearer", "expires_in": 48 * 3600}
        if method == "POST" and path == "/api/users/api-tokens":
            made, number = f"api-{new_id()}", len(self.api_tokens) + 1
            self.tokens[made], self.api_tokens[number] = user, (made, body["name"])
            return 201, {"name": body["name"], "id": number, "createdAt": self.now(), "token": made}
        m = re.fullmatch(r"/api/users/api-tokens/(\d+)", path)
        if m and method == "DELETE":
            if int(m.group(1)) not in self.api_tokens:
                return 404, {"detail": "not found"}
            gone, name = self.api_tokens.pop(int(m.group(1)))
            self.tokens.pop(gone, None)
            return 200, {"tokenDelete": name}
        if path == "/api/admin/backups" or path.startswith("/api/admin/backups/"):
            return self._backups(method, path, user)
        if method == "GET" and path == "/api/recipes":
            items = sorted(self.recipes.values(), key=lambda r: r["createdAt"],
                           reverse=q.get("orderDirection") == "desc")
            m = re.fullmatch(r'createdAt > "([^"]+)"', q.get("queryFilter", ""))
            if m:
                items = [r for r in items if r["createdAt"] > re.sub(r"(\+00:00|Z)?$", "Z", m.group(1), count=1)]
            elif q.get("queryFilter"):
                return 400, {"detail": "unsupported filter in fake"}
            if q.get("search"):
                items = [r for r in items if q["search"].casefold() in r["name"].casefold()]
            return 200, self._page([_summary(r) for r in items], q)
        if method == "POST" and path == "/api/recipes":  # like Mealie: it starts with one line and one step, and the answer is only its address
            return 201, self.add_recipe(body["name"], ["1 Cup Flour"], steps=["Recipe steps as well as other fields in the recipe page support markdown syntax."])["slug"]
        if method == "POST" and path == "/api/recipes/create/ai":
            if self.old:
                return 405, {"detail": "Method Not Allowed"}
            found = re.search(rb"name=([\w ]+)", body["files"][0][3])
            return 201, self.add_recipe(found[1].decode() if found else f"Imported {len(self.recipes)}", ["1 cup flour"], steps=["Mix."])["slug"]
        if method == "POST" and path == "/api/recipes/test-scrape-url":
            if body.get("useOpenAI") is not False:
                return 422, {"detail": "the fake only reads pages without AI"}
            return 200, copy.deepcopy(self.pages.get(body["url"], "recipe_scrapers was unable to scrape this URL"))
        m = re.fullmatch(r"/api/recipes/([^/]+)", path)
        if m:
            recipe = self._find_recipe(unquote(m.group(1)))
            if recipe is None:
                return 404, {"detail": "not found"}
            if method == "GET":
                return 200, copy.deepcopy(recipe)
            if method == "PATCH":
                return self._patch(recipe, body or {})
            if method == "DELETE":
                del self.recipes[recipe["slug"]]
                return 200, copy.deepcopy(recipe)
        if method == "POST" and path == "/api/parser/ingredients":
            return 200, [self._parse(line) for line in body["ingredients"]]
        if path == "/api/foods":
            if method == "GET":
                return 200, self._page(copy.deepcopy(self.foods), q)
            if method == "POST":
                return 201, copy.deepcopy(self.add_food(body["name"], body.get("pluralName")))
        if path == "/api/units":
            if method == "GET":
                return 200, self._page(copy.deepcopy(self.units), q)
            if method == "POST":
                return 201, copy.deepcopy(self.add_unit(body["name"], body.get("pluralName"), body.get("abbreviation") or "", standard=(body.get("standardQuantity"), body.get("standardUnit"))))
        if path == "/api/groups/labels" and method == "GET":
            return 200, self._page(copy.deepcopy(self.labels), q)
        m = re.fullmatch(r"/api/(food|unit)s/([^/]+)", path)
        if m and method == "GET":
            found = next((x for x in (self.foods if m.group(1) == "food" else self.units) if x["id"] == m.group(2)), None)
            return (200, copy.deepcopy(found)) if found else (404, {"detail": "not found"})
        if m and method == "PUT":
            return self._merge(m.group(1), body or {}) if m.group(2) == "merge" else self._put_item(m.group(1), m.group(2), body or {})
        if path == "/api/organizers/categories":
            if method == "GET":
                return 200, self._page(copy.deepcopy(self.categories), q)
            if method == "POST":
                return 201, copy.deepcopy(self.add_category(body["name"]))
        if path == "/api/organizers/tags":
            if method == "GET":
                tags = copy.deepcopy(self.tags)
                for t in tags:  # like Mealie: how many recipes use each tag
                    t["recipeCount"] = sum(any(x.get("id") == t["id"] for x in r.get("tags") or [])
                                           for r in self.recipes.values())
                return 200, self._page(tags, q)
            if method == "POST":
                return 201, copy.deepcopy(self.add_tag(body["name"]))
        m = re.fullmatch(r"/api/organizers/(tags|categories)/([^/]+)", path)
        if m and method == "DELETE":  # like Mealie: it also comes off every recipe
            table, key = (self.tags, "tags") if m.group(1) == "tags" else (self.categories, "recipeCategory")
            found = next((x for x in table if x["id"] == m.group(2)), None)
            if found is None:
                return 404, {"detail": "not found"}
            table.remove(found)
            for r in self.recipes.values():
                r[key] = [x for x in r[key] if x["id"] != found["id"]]
            return 200, copy.deepcopy(found)
        return 404, {"detail": f"fake has no route for {method} {path}"}

    def lines_with(self, item_id):
        """(recipe, line, "food" or "unit") for each line that uses it."""
        return [(r, line, k) for r in self.recipes.values() for line in r["recipeIngredient"] for k in ("food", "unit")
                if (line.get(k) or {}).get("id") == item_id]

    def _put_item(self, kind, item_id, body):
        table = self.foods if kind == "food" else self.units
        item = next((x for x in table if x["id"] == item_id), None)
        if item is None:
            return 404, {"detail": "not found"}
        if not body.get("name"):
            return 422, {"detail": "name is missing"}
        if any(x["name"] == body["name"] and x is not item for x in table):
            return 409, {"detail": "already exists"}
        empty = {"name": "", "pluralName": None, "description": "", "extras": {}, "labelId": None, "aliases": [], "abbreviation": "", "pluralAbbreviation": "",
                 "useAbbreviation": False, "fraction": True, "standardQuantity": None, "standardUnit": None, "householdsWithIngredientFood": []}
        item.update({k: copy.deepcopy(body.get(k, v)) for k, v in empty.items() if k in item or k in body and kind == "food"})
        if kind == "food":
            item["label"] = next((copy.deepcopy(x) for x in self.labels if x["id"] == item["labelId"]), None)
        if self.put_does:
            self.put_does(item)
        for _, line, k in self.lines_with(item_id):
            line[k] = copy.deepcopy(item)
        return 200, copy.deepcopy(item)

    def _merge(self, kind, body):
        big, table = kind.title(), self.foods if kind == "food" else self.units
        if set(body) != {f"from{big}", f"to{big}"}:
            return 422, {"detail": "wrong fields"}
        first, second = (next((x for x in table if x["id"] == body[k]), None) for k in (f"from{big}", f"to{big}"))
        if first is None or second is None:
            return 500, {"detail": f"Failed to merge {kind}s"}
        done = 200, {"message": f"Successfully merged {kind}s", "error": False}
        if self.merge_does:
            self.merge_does(first, second)
            return done
        self.really_merge(first, second)
        return done

    def really_merge(self, first, second):
        kind, table = ("food", self.foods) if first in self.foods else ("unit", self.units)
        for recipe, line, k in self.lines_with(first["id"]):
            line[k] = copy.deepcopy(second)
            if self.merge_touches:
                recipe["updatedAt"] = recipe["dateUpdated"] = self.now()
        table.remove(first)
        self.merges.append((kind, first["name"], second["name"]))

    def _duplicate(self, recipe, body):
        """Like Mealie (v3.33.0): new recipe, step and ingredient ids; the links in the steps keep the old ids, so they lead nowhere;
        the picture is copied, comments are not."""
        made = copy.deepcopy(recipe)
        name = body.get("name") or recipe["name"]
        base = slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        n = 1
        while slug in self.recipes:
            n += 1
            slug = f"{base}-{n}"
        for line in made["recipeIngredient"]:
            line["referenceId"] = new_id()
        for step in made["recipeInstructions"]:
            step["id"] = new_id()
        stamp = self.now()
        made.update(id=new_id(), slug=slug, name=name, userId=self.user["id"], comments=[], dateAdded=stamp[:10],
                    dateUpdated=stamp, createdAt=stamp, updatedAt=stamp)
        self.recipes[slug] = made
        return copy.deepcopy(made)
    def add_backup(self, name=None, size="12.3 MB") -> dict:
        self._backup_number += 1
        item = {"name": name or f"mealie_2026.01.01.00.00.{self._backup_number:02d}.zip", "date": self.now(), "size": size}
        self.backups.insert(0, item)  # newest first
        return item

    def _backups(self, method, path, user):
        if not user["admin"]:
            return 403, {"detail": "Forbidden"}
        if path == "/api/admin/backups":
            if method == "GET":
                return 200, {"imports": copy.deepcopy(self.backups), "templates": []}
            if method == "POST":
                self.add_backup()
                return 201, {"message": "Backup created successfully", "error": False}
        elif method == "GET":
            name, token = unquote(path.rsplit("/", 1)[1]), f"file-token-{new_id()}"
            self.file_tokens[token] = name
            return 200, {"fileToken": token}
        elif method == "DELETE":
            name = unquote(path.rsplit("/", 1)[1])
            found = next((b for b in self.backups if b["name"] == name), None)
            if found is None:
                return 400, {"detail": {"message": "File not found", "error": True}}
            self.backups.remove(found)
            return 200, {"message": f"{name} successfully deleted", "error": False}
        return 404, {"detail": "not found"}

    def _find_recipe(self, key):
        if key in self.recipes:
            return self.recipes[key]
        return next((r for r in self.recipes.values() if r["id"] == key), None)

    def _page(self, items, q):
        per = int(q.get("perPage", 50))
        page = int(q.get("page", 1))
        total_pages = max(1, -(-len(items) // per)) if per > 0 else 1
        chunk = items[(page - 1) * per: page * per] if per > 0 else items
        return {"page": page, "per_page": per, "total": len(items), "total_pages": total_pages,
                "items": chunk, "next": None, "previous": None}

    def _patch(self, recipe, body):
        locked = recipe["settings"].get("locked")
        if not self.user["admin"] and recipe["userId"] != self.user["id"] and locked:
            return 403, {"detail": "You do not have permission to edit this recipe."}
        if "name" in body and body["name"] != recipe["name"]:  # like Mealie: a new name is a new address
            old = recipe["slug"]
            new = slugify(body["name"]) or old
            if any(slug == new and r is not recipe for slug, r in self.recipes.items()):
                return 400, {"detail": "Recipe already exists"}
            del self.recipes[old]
            self.recipes[new] = recipe
            recipe["slug"] = new
        for key, value in body.items():
            if key in ("id", "groupId", "createdAt", "updatedAt", "update_at"):
                continue
            value = copy.deepcopy(value)
            if key == "recipeIngredient":
                value = [self._store_line(line) for line in value]
            if key == "extras":
                value = {k: str(v) for k, v in (value or {}).items()}
            if key == "tags":
                value = [next((t for t in self.tags if t["id"] == tag.get("id")), None) or self.add_tag(tag["name"])
                         for tag in value]
            if key == "recipeCategory":
                value = [next((c for c in self.categories if c["id"] == cat.get("id")), None)
                         or self.add_category(cat["name"]) for cat in value]
            recipe[key] = value
        # Like Mealie 3.33: every save re-creates the steps, each with a new id.
        recipe["recipeInstructions"] = [{**step, "id": new_id()} for step in recipe.get("recipeInstructions") or []]
        if self.patch_mutator:
            self.patch_mutator(recipe)
        stamp = self.now()
        recipe["updatedAt"] = recipe["dateUpdated"] = stamp
        return 200, copy.deepcopy(recipe)

    def _photo(self, recipe, method, body):
        if method == "POST" and body.get("url") in self.bad_images:
            return 400, {"detail": "Url is not an image"}
        status, _ = self._patch(recipe, {"image": new_id()[:4] if method == "POST" else None})
        if status == 200 and method == "POST":
            self.recipe_photos[recipe["id"]] = TINY_PHOTO
        elif status == 200:
            self.recipe_photos.pop(recipe["id"], None)
        return status, None

    def _store_line(self, line):
        """Like Mealie's auto_init: unknown or missing ids create new rows."""
        line = {**self.text_line(""), **line}
        for key, table, make in (("food", self.foods, self.add_food), ("unit", self.units, self.add_unit)):
            obj = line.get(key)
            if obj:
                known = next((x for x in table if x["id"] == obj.get("id")), None)
                line[key] = copy.deepcopy(known or make(obj["name"]))
        line["referenceId"] = line.get("referenceId") or new_id()
        line["display"] = line.get("display") or " ".join(
            str(p) for p in (line.get("quantity") or "", (line.get("unit") or {}).get("name", ""),
                             (line.get("food") or {}).get("name", ""), line.get("note") or "") if p)
        return line

    def _parse(self, text):
        if text in self.parse_results:
            return copy.deepcopy(self.parse_results[text])
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s+(\S+)\s+(.+)$", text)
        qty, unit_obj, food_obj, note = 0, None, None, ""
        if m:
            qty = float(m.group(1))
            word = m.group(2).lower()
            unit_obj = next((u for u in self.units if word in {u["name"].lower(), (u["pluralName"] or "").lower(),
                                                                u["abbreviation"].lower()}), None) or {"name": word}
            food_obj = next((f for f in self.foods if f["name"].lower() == m.group(3).lower()), None) or {"name": m.group(3)}
        else:
            note = text
        return {"input": text,
                "confidence": {"average": 0.95 if m else 0.5, "quantity": 1, "unit": 0.9, "food": 0.9, "comment": None},
                "ingredient": {"quantity": qty, "unit": copy.deepcopy(unit_obj), "food": copy.deepcopy(food_obj),
                               "note": note, "display": text, "title": None, "originalText": text,
                               "substitutions": [], "referenceId": new_id(), "referencedRecipe": None}}
