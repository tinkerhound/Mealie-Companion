"""Does Companion work with this release of Mealie? Run against a REAL Mealie that is new, empty and thrown away afterwards.

    python -m tests.real_mealie --throwaway http://127.0.0.1:9925 [--expect v3.33.0] [--wait 180] [--summary out.md] [--result out.json]

It writes, changes and deletes. So it only starts with ``--throwaway``, for an address on this computer, on a Mealie where the
default admin still signs in, with no other user, recipe, food, tag, category, cookbook or backup. It never reads Companion's own
settings or token.

``--expect`` also says: I started this one myself, just now. Then an answer that Companion can't use before the first check, like a
sign-in that fails, is "failed" and not "refused".

Everything goes through Companion's own code: the client, the writer, and the real ``python -m companion`` process. Only what Companion
itself never does (make a recipe or a unit) is asked for here. ``.github/workflows/mealie-release.yml`` runs it for each new release.

Outcomes: "passed", "failed" (Companion and this Mealie do not fit), "not_run" (Mealie did not start, or went away: that says
nothing about Companion) and "refused". The exit code is 0 only for "passed".
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from companion import backup_check, mealie_backup, merge
from companion.config import load_config
from companion.easy import build_steps, ensure_cookbook
from companion.httpclient import AUTH, BAD_RESPONSE, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from companion.loop import run_self_test
from companion.mealie import MealieClient, renew_sign_in, sign_in
from companion.preview import PREVIEW_FILE
from companion.state import STATUS_FILE
from companion.same_names import FOOD, UNIT, aliases
from companion.store import SnapshotStore
from companion.web.jobs import Job
from companion.writer import (MARKERS, STABLE_FIELDS, EditedMeanwhile, apply_change, find_or_create_tag, marker_value, slugify, undo,
                              verify_answer, with_marker, with_tag)
from tests.fake_ai import FakeAI
from tests.real_merge import _recipe as recipe_with, check_kind

PROJECT = Path(__file__).resolve().parent.parent
ADMIN, PASSWORD = "changeme@example.com", "MyPassword"  # what every new Mealie starts with, as its documentation says
PASSED, FAILED, NOT_RUN, REFUSED = "passed", "failed", "not_run", "refused"
OK, WRONG, SKIPPED = "ok", "failed", "not checked"
START = "A new Mealie lets Companion in"
ADDRESS = re.compile(r"http://(localhost|127\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|\[::1\])(:[0-9]{1,5})?/?")
NOTHING_IN = (("/api/recipes", "recipes"), ("/api/organizers/tags", "tags"), ("/api/organizers/categories", "categories"),
              ("/api/households/cookbooks", "cookbooks"), ("/api/foods", "foods"))
NOT_COVERED = ("reading a recipe's web page and fetching a photo (Mealie needs the internet for those)",
               "a user of Mealie who is not an admin, and saving a recipe that is locked",
               "whether a photo stays when a recipe is saved", "whether a restore of the backup works")
UNITS = (("cup", "cups", 1, "cup"), ("pound", "pounds", 1, "pound"), ("teaspoon", "teaspoons", 1, "teaspoon"))


class Refused(Exception):
    """Not a Mealie that may be written to."""


class NotRun(Exception):
    """Mealie could not be tested."""


class Unfit(Exception):
    """A new Mealie that we started does not even let Companion in."""


class Wrong(Exception):
    """Something Companion relies on is different."""


def expect(ok: Any, message: str) -> None:
    if not ok:
        raise Wrong(message)


# --- may we? -----------------------------------------------------------------------------


def loopback_address(url: str) -> str:
    """The address without a slash at the end, if it is this computer; else Refused. Only a few plain ways to write it are taken,
    because what reads an address later may read an odd one differently."""
    found = ADDRESS.fullmatch(url)
    try:
        if not found or not 0 < int((found[2] or ":80")[1:]) < 65536:
            raise ValueError
        if found[1] != "localhost":
            ipaddress.ip_address(found[1].strip("[]"))
    except ValueError:
        raise Refused("this test writes and deletes, so it only works on a Mealie on this computer: give a plain address like "
                      "http://127.0.0.1:9925") from None
    return url.rstrip("/")


def away(exc: HttpError) -> bool:
    """Nobody is there, or only a proxy that says so."""
    return exc.kind in (NETWORK, TIMEOUT) or exc.status in (502, 503, 504)


def wait_for_mealie(url: str, seconds: float, ours: bool = False) -> str:
    """Its version, once it answers."""
    client, end = MealieClient(url, "", timeout=5, retries=0), time.monotonic() + seconds
    while True:
        try:
            return str(client.about()["version"])
        except HttpError as exc:
            if time.monotonic() >= end:
                if ours and not away(exc):
                    raise Unfit(f"its version can't be read ({exc})") from None
                raise NotRun(f"Mealie did not answer within {seconds:.0f} seconds ({exc})") from None
        time.sleep(1)


def how_many(client: MealieClient, path: str) -> int:
    """At least this many. A list that says it has more than it shows is not empty."""
    data = client.http.request("GET", path, params={"page": 1, "perPage": 2})
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise HttpError(BAD_RESPONSE, f"{path}: not a list with items")
    total, pages = data.get("total") or 0, data.get("total_pages")
    if not isinstance(total, int) or not isinstance(pages, int):
        raise HttpError(BAD_RESPONSE, f"{path}: the number of items or pages is not a number")
    return max(len(data["items"]), total, 2 if pages > 1 else 0)


def open_new_mealie(url: str, ours: bool = False) -> tuple[MealieClient, str]:
    """A client for the default admin, and the session token. Refused if this Mealie is in use. Changes nothing."""
    try:
        token, _ = sign_in(url, ADMIN, PASSWORD)
    except HttpError as exc:
        if away(exc):
            raise NotRun(f"signing in did not work ({exc})") from None
        if ours:
            raise Unfit(f"the default admin can't sign in ({exc})") from None
        if exc.status is not None and 400 <= exc.status < 500:
            raise Refused("the default admin of a new Mealie can't sign in, so this one is in use (or a new Mealie no longer starts with "
                          "that admin)") from None
        raise NotRun(f"signing in did not work ({exc})") from None
    client = MealieClient(url, token, backoff=0.5)
    try:
        for path, what in NOTHING_IN:
            if how_many(client, path):
                raise Refused(f"this Mealie has {what}, so it is not a new one")
        if client.list_backups():
            raise Refused("this Mealie has backups, so it is not a new one")
    except HttpError as exc:
        if ours and not away(exc):
            raise Unfit(f"its lists can't be read ({exc})") from None
        raise (NotRun if ours else Refused)(f"could not see that this Mealie is empty ({exc})") from None
    try:  # Companion itself never asks for this: when it can't be told, that is no finding, but nothing is written either
        users = how_many(client, "/api/admin/users")
    except HttpError as exc:
        raise Refused(f"could not see how many users this Mealie has ({exc})") from None
    if users != 1:
        raise Refused(f"this Mealie has {users} users, so it is not a new one")
    return client, token


# --- the checks ----------------------------------------------------------------------------

CHECKS: list[tuple[str, Callable]] = []


def check(name: str):
    def add(fn):
        CHECKS.append((name, fn))
        return fn
    return add


def text_line(text: str) -> dict:
    """An ingredient as every import leaves it: only text."""
    return {"quantity": 0, "unit": None, "food": None, "referencedRecipe": None, "note": text, "display": "", "title": None,
            "originalText": None, "substitutions": [], "referenceId": str(uuid.uuid4())}


def step(text: str, *links: str) -> dict:
    return {"title": "", "summary": "", "text": text, "ingredientReferences": [{"referenceId": x} for x in links]}


def step_texts(recipe: dict) -> list[str]:
    return [s["text"] for s in recipe["recipeInstructions"]]


def links(recipe: dict) -> list[list[str]]:
    return [sorted(r["referenceId"] for r in s.get("ingredientReferences") or []) for s in recipe["recipeInstructions"]]


def gone(client: MealieClient, key: str) -> bool:
    try:
        client.get_recipe(key)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            return True
        raise
    return False


class Test:
    def __init__(self, url: str, client: MealieClient, session: str, folder: Path, version: str, expected: str = ""):
        self.url, self.client, self.session, self.folder = url, client, session, folder
        self.version, self.expected = version, expected
        self.store = SnapshotStore(folder / "writer")
        self.made_token = ""
        self.notes: list[str] = []
        self.log = ""  # of the process, for the output when a check fails
        self.units: dict[str, dict] = {}
        self.foods: dict[str, dict] = {}

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    # --- what Companion itself never makes

    def seed(self) -> None:
        """Units with a standard size come from Mealie's own list, as people have them."""
        http = self.client.http
        try:
            http.request("POST", "/api/groups/seeders/units", body={"locale": "en-US"})
        except HttpError as exc:
            self.note(f"Mealie did not fill in its own units ({exc}), so the test made a few itself.")
        have = {u["name"].lower() for u in self.client.list_units()}
        for name, plural, size, standard in UNITS:
            if name not in have:
                http.request("POST", "/api/units", body={"name": name, "pluralName": plural, "standardQuantity": size, "standardUnit": standard})
        self.units = {u["name"].lower(): u for u in self.client.list_units()}
        if not all(self.units[name].get("standardQuantity") and self.units[name].get("standardUnit") for name, *_ in UNITS):
            self.note("Units have no standard size any more, so Mealie would not convert them by itself (standardQuantity, standardUnit).")
        have = {f["name"].lower() for f in self.client.list_foods()}
        for name in ("flour", "sugar", "butter", "beef"):
            if name not in have:
                self.client.create_food(name)
        self.foods = {f["name"].lower(): f for f in self.client.list_foods()}

    def recipe(self, name: str, lines: tuple[str, ...] = ("2 cups flour", "1 cup sugar"), steps: tuple[str, ...] = ("Mix.", "Bake."), **more) -> dict:
        """The first step gets a link to the first line."""
        slug = self.client.http.request("POST", "/api/recipes", body={"name": name})
        expect(isinstance(slug, str), "making a recipe did not answer with its address")
        ings = [text_line(t) for t in lines]
        made = self.client.patch_recipe(slug, {"recipeIngredient": ings, "recipeInstructions": [step(t, *([ings[0]["referenceId"]] if ings and not i else []))
                                                                                               for i, t in enumerate(steps)], **more})
        expect([x["note"] for x in made["recipeIngredient"]] == list(lines), "the ingredient lines of a new recipe were not kept as text")
        expect(step_texts(made) == list(steps), "the steps of a new recipe were not kept")
        return self.client.get_recipe(slug)

    def write(self, base: dict, changes: dict, feature: str) -> dict:
        """Through Companion's writer, which compares the answer itself; and what is read back must say the same."""
        apply_change(self.client, self.store, base, changes, feature=feature)
        now = self.client.get_recipe(base["id"])
        problems = verify_answer(changes, base, now)
        expect(not problems, f"read again, the recipe is not what was written: {'; '.join(problems)}")
        return now

    def new(self, there: Callable[[], list[dict]], make: Callable[[], dict]) -> dict:
        """What was made just now, and was not there before: only that may be deleted again."""
        before = {x["id"] for x in there()}
        made = make()
        expect(made["id"] not in before, "something that was there already was given as new")
        return made

    # --- the real process

    def token(self) -> str:
        """An access token, as a person makes one for Companion."""
        if not self.made_token:
            self.made_token = self.client.create_api_token("Companion")["token"]
        return self.made_token

    def env(self, data: Path, **settings: str) -> dict[str, str]:
        """Only this: nothing of a Companion that is set up on this computer."""
        return {"PATH": os.environ.get("PATH", ""), "HOME": str(self.folder), "PYTHONPATH": str(PROJECT), "PYTHONDONTWRITEBYTECODE": "1",
                "no_proxy": "*", "DATA_DIR": str(data), "WEB_PORT": "0", "MEALIE_URL": self.url, "MEALIE_TOKEN": self.token(),
                "POLL_SECONDS": "10", "SETTLE_SECONDS": "0", "UPDATE_CHECK": "false", **settings}

    def command(self, env: dict, *args: str) -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-m", "companion", *args], env=env, cwd=self.folder, capture_output=True, text=True, timeout=300)
        self.log = done.stdout + done.stderr
        return done.returncode, self.log

    def service(self, env: dict, ready: Callable[[], Any], what: str, seconds: float = 90) -> None:
        """Run the service until ``ready``, then stop it."""
        out = self.folder / "service.log"
        with open(out, "w", encoding="utf-8") as f:
            process = subprocess.Popen([sys.executable, "-m", "companion", "run"], env=env, cwd=self.folder, stdout=f, stderr=subprocess.STDOUT)
        try:
            end = time.monotonic() + seconds
            while not ready():
                expect(process.poll() is None, f"Companion stopped by itself, before: {what}")
                expect(time.monotonic() < end, f"this did not happen within {seconds:.0f} seconds: {what}")
                time.sleep(0.1)
        finally:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(60)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            self.log = out.read_text(encoding="utf-8", errors="replace")


def read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@check("Version and signed-in user")
def _about(t: Test) -> None:
    expect(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", t.version), f"the version reads {t.version!r}, not like v3.33.0")
    expect(not t.expected or t.version == t.expected, f"Mealie says it is {t.version}, and {t.expected} was started")
    expect(t.client.current_user()["admin"] is True, "the first user is not shown as an admin")


@check("Sign-in and access tokens")
def _tokens(t: Test) -> None:
    fresh, _ = renew_sign_in(t.url, t.session)
    expect(MealieClient(t.url, fresh).current_user()["id"] == t.client.current_user()["id"], "a renewed sign-in is another user")
    made = MealieClient(t.url, t.session).create_api_token("Companion test")
    expect(made.get("id") is not None, "a new access token has no id, so it can't be removed")
    other = MealieClient(t.url, made["token"], retries=0)
    other.current_user()
    MealieClient(t.url, t.session).delete_api_token(made["id"])
    for what, use in (("a deleted access token", other.current_user), ("a wrong password", lambda: sign_in(t.url, ADMIN, "wrong"))):
        try:
            use()
        except HttpError as exc:
            expect(exc.kind == AUTH, f"{what} gives {exc}, not 401")
        else:
            raise Wrong(f"{what} still works")
    sign_in(t.url, ADMIN, PASSWORD)


@check("Ingredient parser")
def _parser(t: Test) -> None:
    wrong = run_self_test(t.client, "nlp")
    expect(not wrong, f"the self-test says: {wrong}")
    before = len(t.client.list_foods()), len(t.client.list_units())
    known, unknown = t.client.parse_ingredients(["2 cups flour", "1 cup xylograph"], "nlp")
    expect(known["ingredient"]["food"].get("id") == t.foods["flour"]["id"], "a food that Mealie has comes without its id")
    expect(known["ingredient"]["unit"].get("id") == t.units["cup"]["id"], "a unit that Mealie has comes without its id")
    expect(isinstance(known["confidence"].get("average"), (int, float)), "there is no average confidence")
    expect(not (unknown["ingredient"]["food"] or {}).get("id"), "a food that Mealie does not have comes with an id")
    noted = t.client.parse_ingredients(["2 cups flour, sifted"], "nlp")[0]["ingredient"]
    expect((noted["food"] or {}).get("id") == t.foods["flour"]["id"] and "sifted" in str(noted["note"]),
           f"“2 cups flour, sifted” gives the food {(noted['food'] or {}).get('name')!r} and the note {noted['note']!r}")
    expect((len(t.client.list_foods()), len(t.client.list_units())) == before, "parsing a line made a new food or unit")


@check("Recipe list, order and search")
def _list(t: Test) -> None:
    made = [t.recipe(f"Listed Soup {n}") for n in ("One", "Two", "Three")]
    ids = [r["id"] for r in made]
    listed = list(t.client.iter_recipes(per_page=2))
    expect(len(listed) == len({r["id"] for r in listed}) and set(ids) <= {r["id"] for r in listed}, "page by page, recipes are missing or there twice")
    expect([r["id"] for r in listed if r["id"] in ids] == ids, "the list is not in the order in which the recipes were made")
    expect({r["id"]: r["updatedAt"] for r in listed}[ids[0]] == made[0]["updatedAt"], "the list and the recipe give another time of the last change")
    newest = t.client.newest_created_at()
    expect(newest == next(r["createdAt"] for r in listed if r["id"] == ids[-1]), "the newest recipe is not the first one in the turned list")
    expect(not list(t.client.iter_recipes(created_after=newest)), "“made after” also gives the recipe of that very moment")
    after = next(r["createdAt"] for r in listed if r["id"] == ids[0])
    expect([r["id"] for r in t.client.iter_recipes(created_after=after)] == ids[1:], "“made after” does not give the recipes made after it")
    expect(ids[1] in [r["id"] for r in t.client.search_recipes("Listed Soup Two")], "search does not find a recipe by its name")
    expect(not t.client.search_recipes("zzqxv"), "search finds recipes for a word that is nowhere")


@check("Saving a part leaves the rest alone")
def _patch(t: Test) -> None:
    base = t.recipe("Patched Stew", extras={"someone-else": "keeps this"}, notes=[{"title": "Tip", "text": "Use a big pot."}])
    raw = t.client.patch_recipe(base["slug"], {"description": "New words"})
    now = t.client.get_recipe(base["id"])
    for answer in (raw, now):
        problems = verify_answer({"description": "New words"}, base, answer)
        expect(not problems, "; ".join(problems))
    expect(raw["updatedAt"] == now["updatedAt"], "the answer to a save and the recipe give another time of the last change")
    expect(now["updatedAt"] > base["updatedAt"], "the time of the last change (updatedAt) did not move")
    expect(links(now) == links(base) and links(now)[0], "the links from steps to ingredients were lost")
    if now.get("dateUpdated") == base.get("dateUpdated"):
        t.note("A save no longer moves dateUpdated. Companion does not use it, but the simulated Mealie moves it.")
    if [s.get("id") for s in now["recipeInstructions"]] == [s.get("id") for s in base["recipeInstructions"]]:
        t.note("Steps keep their id on a save. Companion does not need new ones, but the simulated Mealie gives them.")
    now = t.write(now, {"extras": with_marker(now["extras"], "parse", marker_value("test"))}, "parse")
    expect(now["extras"].get("someone-else") == "keeps this", "extra fields of others were lost")
    again = t.client.patch_recipe(base["slug"], {"extras": {"number": 5}})
    expect(again["extras"] == {"number": "5"}, f"extra fields are not replaced as a whole and kept as text: {again['extras']!r}")


@check("Nothing else in a recipe is lost")
def _keeps(t: Test) -> None:
    base = t.recipe("Full Curry", ("2 cups flour", "1 cup sugar"))
    first, second = base["recipeIngredient"]
    other = [{"substituteFoodId": t.foods["butter"]["id"], "note": "or this"}]
    full = {"orgURL": "https://example.com/curry", "recipeYield": "bowls", "recipeYieldQuantity": 3,
            "settings": {**base["settings"], "showNutrition": not base["settings"].get("showNutrition")},
            "recipeIngredient": [{**first, "title": "For the base"}, {**second, "food": t.foods["sugar"], "substitutions": other}],
            "recipeInstructions": [{**s, "title": "Part", "summary": "In short", "durationSeconds": 600} for s in base["recipeInstructions"]]}
    t.client.patch_recipe(base["slug"], full)
    problems = verify_answer(full, base, t.client.get_recipe(base["id"]))
    expect(not problems, f"Mealie does not take all of a full recipe: {'; '.join(problems)}")

    # How these are filled in is not something Companion does, so not being able to is no finding.
    def tool() -> None:
        made = t.client.http.request("POST", "/api/organizers/tools", body={"name": "Test Wok"})
        t.client.patch_recipe(base["slug"], {"tools": [made]})
    for key, fill in (("tools", tool), ("rating", lambda: t.client.patch_recipe(base["slug"], {"rating": 4})),
                      ("comments", lambda: t.client.http.request("POST", "/api/comments", body={"recipeId": base["id"], "text": "Good"}))):
        why = "it was not kept"
        try:
            fill()
        except HttpError as exc:
            why = str(exc)
        if not t.client.get_recipe(base["id"]).get(key):
            t.note(f"The test could not fill in {key} ({why}), so it was not checked that a save keeps it.")

    before = t.client.get_recipe(base["id"])
    now = t.write(before, {"extras": with_marker(before["extras"], "parse", marker_value("test"))}, "parse")
    now = t.write(now, {"recipeIngredient": now["recipeIngredient"], "recipeInstructions": now["recipeInstructions"], "notes": [{"title": "", "text": "New"}]}, "measure")
    swaps = lambda r: [[(x.get("substituteFoodId") or (x.get("substituteFood") or {}).get("id"), x.get("note")) for x in line.get("substitutions") or []]  # noqa: E731
                       for line in r["recipeIngredient"]]
    expect(swaps(now) == swaps(before) and any(swaps(now)), "a save changed what an ingredient can be replaced with")
    said = lambda r: [c.get("text") for c in r.get("comments") or []]  # noqa: E731
    for what, same in (("rating", now.get("rating") == before.get("rating")), ("comments", said(now) == said(before))):
        if not same:
            t.note(f"A save of something else changed the {what} of a recipe. Look at this one: Companion does not check it.")


@check("Everything Companion writes, and undo")
def _write(t: Test) -> None:
    base = t.recipe("Written Pie")
    lines = [{**line, "note": "", "quantity": q, "unit": t.units["cup"], "food": t.foods[food], "originalText": line["note"]}
             for line, q, food in zip(base["recipeIngredient"], (2, 1 / 3), ("flour", "sugar"))]
    tag, category = t.client.create_tag("Test Written"), t.client.create_category("Test Written Course")
    now = t.write(base, {"recipeIngredient": lines, "recipeInstructions": [{**s, "text": s["text"] + " Slowly.", "title": "Part"} for s in base["recipeInstructions"]],
                         "tags": with_tag(base["tags"], tag), "recipeCategory": [category], "notes": [{"title": "Note", "text": "Words"}],
                         "recipeServings": 6, "prepTime": "15 minutes", "performTime": "1 hour 10 minutes", "nutrition": {**(base.get("nutrition") or {}), "calories": "250"},
                         "extras": with_marker(base["extras"], "parse", marker_value("test"))}, "parse")
    expect(links(now) == links(base), "the links from steps to ingredients were lost")
    try:
        apply_change(t.client, t.store, base, {"recipeServings": 8}, feature="tidy")
    except EditedMeanwhile:
        pass
    else:
        raise Wrong("an edit in the meantime was not noticed")
    undo(t.client, t.store, base["id"])
    back = t.client.get_recipe(base["id"])
    problems = [p for p in verify_answer({}, base, back) if not p.startswith("extras")]
    expect(not problems, f"undo did not put everything back: {'; '.join(problems)}")


@check("A new name")
def _rename(t: Test) -> None:
    base, other = t.recipe("Plain Name"), t.recipe("Taken Name")
    now = t.write(base, {"name": "Crème Brûlée & Friends' Pie"}, "titles")
    expect(now["slug"] == slugify(now["name"]), f"the address of a renamed recipe is {now['slug']!r}, not {slugify(now['name'])!r}")
    try:
        t.client.patch_recipe(now["slug"], {"name": other["name"]})
    except HttpError as exc:
        expect(exc.status is not None and 400 <= exc.status < 500, f"a name that is taken gives {exc}, not a clear refusal")
        expect(t.client.get_recipe(other["slug"])["id"] == other["id"], "a refused name changed the other recipe")
    else:
        t.note("Mealie took a name that another recipe has. Companion looks for that first, but the simulated Mealie refuses it.")


@check("Tags and categories")
def _organizers(t: Test) -> None:
    base = t.recipe("Tagged Salad")
    tag = t.new(t.client.list_tags, lambda: find_or_create_tag(t.client, "Test Label"))
    expect(find_or_create_tag(t.client, "test label")["id"] == tag["id"], "a tag that is there was not found again")
    keep, category = t.client.create_tag("Test Keep"), t.new(t.client.list_categories, lambda: t.client.create_category("Test Course"))
    t.write(base, {"tags": with_tag(with_tag([], tag), keep), "recipeCategory": [category]}, "tags")
    count = next(x for x in t.client.list_tags() if x["id"] == tag["id"]).get("recipeCount")
    expect(count in (None, 1), f"Mealie counts {count!r} recipes with a tag that one has")
    if count is None:
        t.note("The list of tags no longer says how many recipes have each tag (recipeCount).")
    expect(category["id"] in [c["id"] for c in t.client.list_categories()], "a new category is not in the list")
    t.client.delete_tag(tag["id"])
    t.client.delete_category(category["id"])
    now = t.client.get_recipe(base["id"])
    expect([x["id"] for x in now["tags"]] == [keep["id"]] and not now["recipeCategory"], "a deleted tag or category is still on the recipe, or took another along")
    expect(tag["id"] not in [x["id"] for x in t.client.list_tags()], "a deleted tag is still in the list")


@check("Copy and delete a recipe")
def _copy(t: Test) -> None:
    base = t.recipe("Copied Bread", extras={"kept": "yes"}, notes=[{"title": "Tip", "text": "Slowly."}], tags=[t.client.create_tag("Test Copied")])
    made = t.client.duplicate_recipe(base["slug"], "Copied Bread (copy)")
    copy = t.client.get_recipe(made["id"])
    expect(copy["id"] != base["id"] and copy["slug"] != base["slug"] and copy["name"] == "Copied Bread (copy)", "the copy is not a recipe of its own with the name asked for")
    expect([x["note"] for x in copy["recipeIngredient"]] == [x["note"] for x in base["recipeIngredient"]] and step_texts(copy) == step_texts(base), "the copy has other ingredients or steps")
    refs = [x["referenceId"] for x in copy["recipeIngredient"]]
    if links(copy)[0] == refs[:1]:
        t.note("The links from steps to ingredients follow into a copy. Companion sets them itself, but in the simulated Mealie they lead nowhere.")
    easy_steps = build_steps(base, [{"title": "", "text": s, "from": n, "kind": "action"} for n, s in enumerate(step_texts(base), 1)], copy)
    copy = t.write(copy, {"recipeInstructions": easy_steps}, "easy")
    expect(links(copy) == [refs[:1], []], "the steps of an easy copy are not linked to the ingredients of that copy")
    lost = [key for key, get in (("extra fields", lambda r: r["extras"]), ("tags", lambda r: [x["id"] for x in r["tags"]]),
                                 ("notes", lambda r: [x.get("text") for x in r.get("notes") or []])) if get(copy) != get(base)]
    if lost:
        t.note(f"A copy no longer has the same {', '.join(lost)}. Companion's own copies would miss them too.")
    if refs == [x["referenceId"] for x in base["recipeIngredient"]]:
        t.note("The ingredients of a copy keep their ids; the simulated Mealie gives new ones.")
    t.client.delete_recipe(copy["slug"])
    expect(gone(t.client, copy["id"]), "a deleted recipe is still there")
    expect(not verify_answer({}, base, t.client.get_recipe(base["id"])), "copying and deleting the copy changed the original")


@check("Cookbook that fills itself by a tag")
def _cookbook(t: Test) -> None:
    tag = t.client.create_tag("Test Cookbook")
    for _ in range(2):  # the second time it is there
        ensure_cookbook(t.client, "Test Cookbook", tag["id"])
    found = [b for b in t.client.list_cookbooks() if b["name"] == "Test Cookbook"]
    expect(len(found) == 1, f"there are {len(found)} cookbooks instead of 1")
    expect(tag["id"] in str(found[0].get("queryFilterString")), "the cookbook lost its filter")


@check("Backup: make, open and delete")
def _backup(t: Test) -> None:
    t.recipe("Backed Up Beans")
    data = t.folder / "backup"
    data.mkdir()
    before = {b["name"] for b in t.client.list_backups()}
    done = mealie_backup.backup_now(data, t.client, keep=7, check=False)
    expect(done.result == mealie_backup.DONE, f"making one: {done.message}")
    new = [b["name"] for b in t.client.list_backups() if b["name"] not in before]
    expect(len(new) == 1, f"there are {len(new)} new backups instead of 1")
    looked = backup_check.check(data, t.client, new[0])
    count = sum(1 for _ in t.client.iter_recipes())
    expect(looked.result == backup_check.FINE, looked.text)
    expect(looked.text.startswith(f"Opens fine, {count} recipe"), f"Mealie has {count} recipes, and the check says: {looked.text}")
    t.client.delete_backup(new[0])
    expect(new[0] not in [b["name"] for b in t.client.list_backups()], "a deleted backup is still in the list")


@check("The service: a new recipe from start to undo")
def _service(t: Test) -> None:
    data = t.folder / "service"
    data.mkdir()
    env = t.env(data, DRY_RUN="true", MEASURE_STEPS="true", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
    status = lambda: read(data / STATUS_FILE)  # noqa: E731
    older = t.recipe("Older Than Companion", ("3 cups flour",))
    t.service(env, lambda: status().get("lastGoodCycle"), "a first good check of Mealie")
    first = status()
    expect(first["healthy"] and first["cutoff"], f"Companion is not healthy: {first.get('unhealthyReasons')}")

    lines = ("2 cups flour", "1 cup sugar", "2 pounds beef")
    base = t.recipe("Companion Test Bake", lines, ("Heat the oven to 350°F.", "Mix the flour and sugar.", "Bake for 30 minutes."), extras={"someone-else": "keeps this"})
    t.service(env, lambda: base["id"] in json.dumps(read(data / PREVIEW_FILE)), "the dry run shows the new recipe")
    expect(t.client.get_recipe(base["id"]) == base, "the dry run changed the recipe")

    settings = data / "settings.yml"
    text = settings.read_text(encoding="utf-8")
    expect("DRY_RUN: true" in text, "the dry run is not in settings.yml")
    settings.write_text(text.replace("DRY_RUN: true", "DRY_RUN: false"), encoding="utf-8")

    def done() -> bool:
        extras = t.client.get_recipe(base["id"])["extras"]
        return MARKERS["parse"] in extras and MARKERS["measure"] in extras
    t.service(env, done, "the new recipe is parsed and has its other measurements")
    now = t.client.get_recipe(base["id"])
    for line, (quantity, unit, food) in zip(now["recipeIngredient"], ((2, "cup", "flour"), (1, "cup", "sugar"), (2, "pound", "beef"))):
        got = (line["quantity"], (line["unit"] or {}).get("id"), (line["food"] or {}).get("id"))
        expect(got == (quantity, t.units[unit]["id"], t.foods[food]["id"]), f"“{quantity} {unit} {food}” was not parsed right: amount {got[0]!r}, "
               f"unit {(line['unit'] or {}).get('name')!r}, food {(line['food'] or {}).get('name')!r}")
    expect("905 g" in (now["recipeIngredient"][2]["note"] or ""), f"2 pounds has {now['recipeIngredient'][2]['note']!r} instead of 905 g behind it")
    expect(step_texts(now) == ["Heat the oven to 350°F (175°C)."] + step_texts(base)[1:], f"the steps are not right: {step_texts(now)!r}")
    expect(links(now) == links(base), "the links from steps to ingredients were lost")
    expect(now["extras"].get("someone-else") == "keeps this", "extra fields of others were lost")
    other = [k for k in STABLE_FIELDS if k not in ("recipeIngredient", "recipeInstructions", "tags", "extras") and now.get(k) != base.get(k)]
    expect(not other, f"this changed too: {', '.join(other)}")
    expect(t.client.get_recipe(older["id"]) == older, "a recipe from before Companion was changed")

    for _ in range(2):  # the measurements, then the parsing
        code, said = t.command(env, "undo", base["slug"])
        expect(code == 0, f"undo says: {said.strip()[-300:]}")
    problems = [p for p in verify_answer({}, base, t.client.get_recipe(base["id"])) if not p.startswith("extras")]
    expect(not problems, f"undo did not put the old text back: {'; '.join(problems)}")


@check("Clearer steps, with a stand-in for the AI")
def _ai(t: Test) -> None:
    base = t.recipe("Clearer Butter Cake", ("1 cup butter", "1 cup sugar", "2 cups flour"),
                    ("mix butter and sugar good until creamy", "add the flour then bake 12 minutes at 350°F"))
    data = t.folder / "ai"
    data.mkdir()
    better = ["Mix the butter and sugar until creamy.", "Add the flour. Bake at 350°F for 12 minutes."]
    with FakeAI() as ai:
        ai.replies.append(json.dumps({"steps": [{"text": s, "from": [n]} for n, s in enumerate(better, 1)], "additions": []}))
        env = t.env(data, DRY_RUN="false", CLEANUP="true", AI_BASE_URL=ai.url, AI_MODEL="fake-model")
        for command in ("suggest", "apply"):
            code, said = t.command(env, command, base["slug"])
            expect(code == 0, f"{command} says: {said.strip()[-300:]}")
    expect(step_texts(t.client.get_recipe(base["id"])) == better, "the clearer steps are not in the recipe")
    code, said = t.command(env, "undo", base["slug"])
    expect(code == 0, f"undo says: {said.strip()[-300:]}")
    expect(step_texts(t.client.get_recipe(base["id"])) == step_texts(base), "undo did not put the old steps back")


@check("Mealie merges two foods as Companion expects")
def _merge_foods(t: Test) -> None:
    check_kind(t.client, FOOD, t.note)


@check("Mealie merges two units as Companion expects")
def _merge_units(t: Test) -> None:
    check_kind(t.client, UNIT, t.note)


@check("Companion merges two foods, from the look to the check afterwards")
def _merge(t: Test) -> None:
    data = t.folder / "merge"
    data.mkdir()
    config, now = load_config(t.env(data, DRY_RUN="false")), lambda: datetime.now(timezone.utc)
    client, cup = MealieClient(t.url, t.token()), t.units["cup"]
    kept, gone = client.create_food("spring onion"), client.create_food("spring onions")
    using = recipe_with(client, "Onion Dip", [(2.5, cup, gone, "sliced"), (1, cup, kept, ""), (0.5, cup, t.foods["butter"], "soft")])
    other = recipe_with(client, "Onion Toast", [(1, cup, kept, "")])
    backups = {b["name"] for b in client.list_backups()}
    try:
        done = mealie_backup.backup_now(data, client, keep=7)
        expect(done.result == mealie_backup.DONE, f"the backup before it: {done.message}")
        merge.look(config, client, Job("look"), now)
        asked = merge.question(data, FOOD, gone["id"], kept["id"])
        expect(not asked["refused"], f"Companion refuses it: {asked['refused']}")
        expect([r["id"] for r in asked["recipes"]] == [using["id"]], "the look did not find the one recipe that uses the food")
        said = merge.merge(config, client, Job("merge"), FOOD, gone["id"], kept["id"], asked["seen"], now, lambda: "")
        expect(not said["bad"], " ".join([said["text"], *said["lines"]]))
    finally:
        for name in {b["name"] for b in client.list_backups()} - backups:
            client.delete_backup(name)
    foods = {f["id"]: f for f in client.list_foods()}
    expect(gone["id"] not in foods, "the food that was merged away is still there")
    expect(aliases(foods[kept["id"]]) == [gone["name"]], "the food that stays did not get the other name")
    wrong = merge.differences(using, client.get_recipe(using["id"]), (FOOD, gone["id"], kept["id"])) + merge.differences(other, client.get_recipe(other["id"]))
    expect(not wrong, f"more than the food changed in a recipe: {'; '.join(wrong)}")


# --- all of it -------------------------------------------------------------------------------


def _still_there(client: MealieClient) -> bool:
    try:
        client.about()
    except HttpError as exc:
        return not away(exc)
    return True


def run(url: str, *, throwaway: bool, expected: str = "", wait: float = 0, only: tuple[str, ...] = (), say: Callable[[str], None] = print) -> dict:
    """{"version", "outcome", "why", "checks": [{"name", "result", "why"}], "notes"}. ``only``: names of checks, for the tests of this script."""
    result: dict = {"version": expected, "outcome": PASSED, "why": "", "checks": [], "notes": []}
    old_proxy, os.environ["no_proxy"] = os.environ.get("no_proxy"), "*"  # a proxy has another "this computer"
    try:
        if not throwaway:
            raise Refused("this test writes and deletes: say --throwaway if that Mealie may be thrown away")
        url = loopback_address(url)
        version = wait_for_mealie(url, wait, bool(expected))
        result["version"] = expected or version
        client, session = open_new_mealie(url, bool(expected))
        with tempfile.TemporaryDirectory(prefix="companion-real-mealie-") as folder:
            _run_checks(Test(url, client, session, Path(folder), version, expected), result, only, say)
    except Refused as exc:
        result.update(outcome=REFUSED, why=str(exc))
    except NotRun as exc:
        result.update(outcome=NOT_RUN, why=str(exc))
    except Unfit as exc:
        if _still_there(MealieClient(url, "", timeout=5, backoff=0.5)):
            result.update(outcome=FAILED, checks=[{"name": START, "result": WRONG, "why": str(exc)}])
            say(f"FAILED  {START}: {exc}")
        else:
            result.update(outcome=NOT_RUN, why=str(exc))
    finally:
        os.environ.pop("no_proxy") if old_proxy is None else os.environ.update(no_proxy=old_proxy)
    say(headline(result))
    return result


def _run_checks(t: Test, result: dict, only: tuple[str, ...], say: Callable[[str], None]) -> None:
    def one(name: str, fn: Callable[[], None]) -> bool:
        why, t.log = "", ""
        try:
            fn()
        except (Wrong, HttpError) as exc:
            why = str(exc)
        except Exception as exc:  # another shape than expected is a finding too, and must not hide the other checks
            why = f"{type(exc).__name__}: {exc}"
        result["checks"].append({"name": name, "result": WRONG if why else OK, "why": why})
        result["notes"] = t.notes
        say(f"{'FAILED' if why else 'ok':8}{name}" + (f": {why}" if why else ""))
        if why:
            result["outcome"] = FAILED
            for line in t.log.splitlines()[-40:]:
                say(f"        | {line}")
            if not _still_there(t.client):
                raise NotRun(f"Mealie stopped answering during “{name}”")
        return not why

    ready = one("Units, foods and recipes to test with", t.seed)
    for name, fn in CHECKS:
        if only and name not in only:
            continue
        if ready or fn in (_about, _tokens):
            one(name, lambda fn=fn: fn(t))
        else:
            result["checks"].append({"name": name, "result": SKIPPED, "why": "there was nothing to test with"})
            say(f"{SKIPPED}: {name}")


# --- in words ----------------------------------------------------------------------------------


def headline(result: dict) -> str:
    version = f"Mealie {result['version']}" if result["version"] else "Mealie"
    bad = sum(c["result"] == WRONG for c in result["checks"])
    return {PASSED: f"{version} works with Companion: all {len(result['checks'])} checks passed.",
            FAILED: f"{version} does not work with Companion as it is now: {bad} of {len(result['checks'])} checks failed.",
            NOT_RUN: f"{version} could not be tested: {result['why']}. This says nothing about Companion.",
            REFUSED: f"Nothing was tested or changed: {result['why']}."}[result["outcome"]]


def plain(text: str, limit: int = 400) -> str:
    """Text from outside as code in Markdown: no links, no formatting, and nobody is called by an @."""
    text = " ".join(str(text).replace("`", "'").split())
    return f"`{text[:limit] + '...' if len(text) > limit else text}`"


def markdown(result: dict) -> str:
    out = [headline({**result, "why": plain(result["why"])} if result["why"] else result), ""]
    if result["checks"]:
        out += [f"- {'✅' if c['result'] == OK else '❌' if c['result'] == WRONG else '➖'} {c['name']}"
                + (f": {plain(c['why'])}" if c["why"] else "") for c in result["checks"]]
        out += ["", *(f"Good to know: {plain(n)}" for n in result["notes"]), *([""] if result["notes"] else []),
                "Not checked: " + "; ".join(NOT_COVERED) + "."]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tests.real_mealie", description="Test Companion against a new, empty Mealie that is thrown away afterwards.")
    p.add_argument("url", help="its address on this computer, like http://127.0.0.1:9925")
    p.add_argument("--throwaway", action="store_true", help="yes, this Mealie may be written to and thrown away")
    p.add_argument("--expect", default="", help="the version that you started for this, like v3.33.0")
    p.add_argument("--wait", type=float, default=0, help="seconds to wait until Mealie answers")
    p.add_argument("--summary", type=Path, help="add the result to this file, as Markdown")
    p.add_argument("--result", type=Path, help="write the result to this file, as JSON")
    args = p.parse_args(argv)
    result = run(args.url, throwaway=args.throwaway, expected=args.expect, wait=args.wait)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as f:
            f.write(markdown(result) + "\n")
    if args.result:
        args.result.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if result["outcome"] == PASSED else 1


if __name__ == "__main__":
    sys.exit(main())
