"""The page New foods: what came into Mealie's lists since a day, who made it if that is known, and nothing is changed."""

import html
import json
import re
from datetime import timedelta, timezone
from unittest import mock

from companion.catalog import Catalog
from companion.lines import Rules
from companion.mealie import MealieClient
from companion.new_foods import FILE, NewFoods
from companion.parse_feature import ParseSettings, process_recipe
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.store import SnapshotStore, read_json, write_json
from tests.fake_mealie import TOKEN
from tests.test_web import NOW, WebTest

PAGE = "/new-foods"


def days_ago(n):
    return (NOW - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%S.000000")


class NewFoodsTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        self.fake.foods.clear()
        self.fake.units.clear()
        self.fake.add_unit("cup", "cups")["createdAt"] = days_ago(400)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0)
        return self.signed_in()

    def food(self, name, days, unit=False):
        made = (self.fake.add_unit if unit else self.fake.add_food)(name)
        made["createdAt"] = days_ago(days)
        return made

    def parse(self, name, lines, dry_run=False):
        self.fake.add_recipe(name, lines)
        slug = next(s for s, r in self.fake.recipes.items() if r["name"] == name)
        with mock.patch.object(self.fake, "now", lambda: days_ago(0)):
            return process_recipe(self.client, SnapshotStore(self.data), self.client.get_recipe(slug), Catalog(self.client.list_foods(), self.client.list_units()),
                                  ParseSettings(rules=Rules(create_foods=True), dry_run=dry_run), now=lambda: NOW)

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def names(self, page):
        return re.findall(r'<div class="grow"><div class="strong">([^<]*)</div>', page)

    def test_it_lists_what_is_new(self):
        b = self.start()
        self.food("flour", 40)
        self.food("2 cups sugar", 3)
        self.food("glug", 5, unit=True)
        self.fake.foods.append({"id": "undated", "name": "old thing"})
        self.parse("Berry Pie", ["2 cups blackberries"])
        self.assertIn(f'href="{PAGE}"', b.get("/").text)
        self.fake.requests.clear()
        page = self.text(b)
        self.assertEqual(self.names(page), ["blackberries", "2 cups sugar", "glug"])
        self.assertRegex(page, r'Made by Companion for <a href="[^"]*/g/home/r/berry-pie"[^>]*>Berry Pie</a>')
        self.assertEqual(page.count("Not made by Companion"), 2)
        self.assertIn("1 has no date in Mealie and is not listed", page)
        self.assertIn(f'href="{self.fake.url}/group/data/foods"', page)
        self.assertEqual(self.names(self.text(b, f"{PAGE}?kind=companion")), ["blackberries"])
        self.assertEqual(self.names(self.text(b, f"{PAGE}?kind=others")), ["2 cups sugar"])
        self.assertEqual(self.names(self.text(b, f"{PAGE}?kind=units")), ["glug"])
        self.assertEqual(self.names(self.text(b, f"{PAGE}?since={days_ago(4)[:10]}")), ["blackberries", "2 cups sugar"])
        self.assertIn("flour", self.names(self.text(b, f"{PAGE}?since=2026-01-01")))
        for odd in ("nonsense", "0001-01-01", "9999-12-31", ""):
            self.text(b, f"{PAGE}?since={odd}")
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_made_before_companion_wrote_it_down(self):
        b = self.start()
        self.parse("Berry Pie", ["2 cups blackberries"])
        (self.data / FILE).unlink()
        self.assertIn("Made by Companion for", self.text(b))
        self.fake.foods[-1]["createdAt"] = days_ago(2)  # another one with that name, made by somebody else
        self.assertNotIn("Made by Companion for", self.text(b))
        for path in (self.data / "snapshots").glob("*/*.json"):
            path.write_text("[]")
        self.text(b)

    def test_put_away_and_back_works_in_a_dry_run_and_changes_nothing(self):
        b = self.start(DRY_RUN="true")
        sugar = self.food("2 cups sugar", 3)
        before = json.dumps([self.fake.foods, self.fake.recipes])
        self.fake.requests.clear()
        r = b.post(PAGE, {"do": "fine", "id": sugar["id"], "since": "2026-10-01"})
        self.assertIn("since=2026-10-01", r.headers["Location"])
        page = self.text(b)
        self.assertIn("“2 cups sugar” is put away. Nothing was changed in Mealie.", page)
        self.assertEqual(self.names(page), [])
        self.assertEqual(self.names(self.text(b, f"{PAGE}?kind=fine")), ["2 cups sugar"])
        b.post(PAGE, {"do": "again", "id": sugar["id"]})
        self.assertEqual(self.names(self.text(b)), ["2 cups sugar"])
        b.post(PAGE, {"do": "fine", "id": "not-there"})
        self.assertIn("not in Mealie any more", self.text(b))
        self.assertEqual(read_json(self.data / FILE)["fine"], [])
        self.assertEqual(json.dumps([self.fake.foods, self.fake.recipes]), before)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_who_may_see_it(self):
        self.start()
        sugar = self.food("sugar", 1)
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        b = self.signed_in("robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        self.assertEqual(b.get(PAGE).status_code, 403)
        self.assertEqual(b.post(PAGE, {"do": "fine", "id": sugar["id"]}, page="/").status_code, 403)
        self.assertNotIn(PAGE, b.get("/").text)
        self.assertEqual(self.signed_in().raw_post(PAGE, {"do": "fine", "id": sugar["id"]}).status_code, 400)  # no token
        self.assertFalse((self.data / FILE).exists())

    def test_mealie_away_and_a_damaged_file(self):
        b = self.start()
        self.food("sugar", 1)
        write_json(self.data / FILE, {"made": 5, "fine": []})
        self.assertEqual(self.names(self.text(b)), ["sugar"])
        self.fake.fail_next("GET", "/api/foods", 500, times=9)
        page = self.text(b)
        self.assertIn('role="alert"', page)
        self.assertNotIn("Nothing here since", page)

    def test_a_file_that_can_not_be_saved_and_an_odd_date(self):
        b = self.start()
        sugar, odd = self.food("sugar", 1), self.food("leek", 1)
        odd["createdAt"] = "9999-12-31T23:59:59"
        self.page.tz = timezone(timedelta(hours=9))
        self.assertEqual(self.names(self.text(b)), ["sugar"])
        with mock.patch("companion.new_foods.write_json", side_effect=PermissionError(13, "Permission denied", "/data/new-foods.json")):
            b.post(PAGE, {"do": "fine", "id": sugar["id"]})
        page = self.text(b)
        self.assertIn("could not save this in its data folder", page)
        self.assertNotIn("Errno", page)

    def test_a_dry_run_writes_nothing_down_and_a_full_disk_stops_nothing(self):
        self.start()
        self.parse("Dry", ["2 cups turnips"], dry_run=True)
        self.assertFalse((self.data / FILE).exists())
        with mock.patch("companion.new_foods.write_json", side_effect=OSError("full")):
            out = self.parse("Real", ["2 cups turnips"])
        self.assertEqual(out.created_foods, ["turnips"])
        self.assertFalse(out.write.dry_run)

    def test_the_last_24_hours(self):
        store, recipe = NewFoods(self.data), {"id": "r", "name": "R", "slug": "r"}
        for hours in (30, 23, 1, -5, -30):
            store.add({"id": str(hours), "name": "x"}, recipe, NOW - timedelta(hours=hours))
        self.assertEqual(store.made_in_a_day(NOW), 3)  # one from "later": the clock was turned back
