"""The page Names of foods: only capitals change, the original names are saved first, and everything can be put back."""

import copy
import html
import json
import re
import time
from unittest import mock

from companion import merge, server
from companion.config import save_changes
from companion.food_case import styled
from companion.options import FOOD_STYLES
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, UNDO, person_mark
from companion.state import stop_writes, write_lock
from companion.store import read_json, write_json
from companion.web import blanks_page, food_names_page as page_
from tests.test_web import NOW, WebTest

PAGE = "/food-names"
NAMES = [("Olive Oil", None), ("Fage Yogurt", "Fage Yogurts"), ("SunButter", None), ("GREEK YOGURT", None), ("crème Fraîche", None), ("Weißwurst", "Weißwürste"), ("butter", None)]


class FoodNamesTest(WebTest):
    def start(self, names=NAMES, **env):
        self.connected(**env)
        self.fake.foods.clear()
        label = self.fake.add_label("Dairy")
        self.foods = [self.fake.add_food(name, plural, aliases=("Other Name",) if n == 0 else ()) for n, (name, plural) in enumerate(names)]
        self.foods[0].update(description="Mine", extras={"a": "B"}, labelId=label["id"], label=copy.deepcopy(label), householdsWithIngredientFood=["home"])
        return self.signed_in()

    def finish(self):
        for _ in range(3000):
            if not self.page.jobs.busy():
                return
            time.sleep(0.01)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def send(self, b, **data):
        r = b.post(PAGE, data)
        self.finish()
        return r

    def ask(self, b, *foods, do="ask"):
        self.asked = html.unescape(b.post(PAGE, {"do": do, "food": [f["id"] for f in foods]}).text)
        found = re.search(r'name="picks" value="(.*?)">', self.asked)
        return found[1] if found else ""

    def rename(self, b, *foods):
        return self.send(b, do="rename", picks=self.ask(b, *(foods or self.foods)))

    def names(self):
        return [(f["name"], f["pluralName"]) for f in self.fake.foods]

    def puts(self):
        return self.fake.count("PUT", "/api/")

    def saved(self):
        return page_.load(self.data)


class PageTests(FoodNamesTest):
    def test_rename_and_undo(self):
        b = self.start()
        before = copy.deepcopy(self.fake.foods)
        for path in ("/", "/blanks", "/same-foods"):
            self.assertIn(f'href="{PAGE}"', b.get(path).text)
        page = self.text(b)
        for words in ("Small letters, names with a capital", 'Olive Oil → <span class="strong">olive oil</span>', "GREEK YOGURT", "4 foods."):
            self.assertIn(words, page)
        self.assertNotIn(">butter<", page)
        self.assertEqual(b.get(re.search(r'href="(/settings/[^"]+)">Change it in Settings', page)[1]).status_code, 200)
        picks = self.ask(b, *self.foods)
        for words in ("Rename 4 foods?", "Only capitals change", "more than one: Fage Yogurts → fage yogurts", "Yes, rename"):
            self.assertIn(words, self.asked)
        self.assertEqual((self.puts(), (self.data / page_.ORIGINALS).exists()), (0, False))
        self.send(b, do="rename", picks=picks)
        self.assertIn("Renamed 4 foods.", self.text(b))
        self.assertEqual(self.names(), [("olive oil", None), ("fage yogurt", "fage yogurts"), ("SunButter", None), ("Greek yogurt", None), ("crème Fraîche", None), ("weißwurst", "weißwürste"), ("butter", None)])
        for now, was in zip(self.fake.foods, before):
            self.assertEqual({k: v for k, v in now.items() if k not in ("name", "pluralName")}, {k: v for k, v in was.items() if k not in ("name", "pluralName")})
        history = self.text(b, "/history")
        for words in ("Renamed 4 foods", "Olive Oil → olive oil", "Only capitals changed", "by Alex"):
            self.assertIn(words, history)
        self.send(b, do="rename", picks=picks)  # the same form again, with Back
        self.assertIn("Nothing was changed.", self.text(b))
        self.assertEqual(self.puts(), 4)
        self.send(b, do="undo", n="1", id=self.foods[0]["id"])
        self.assertEqual(self.names()[0], ("Olive Oil", None))
        self.assertIn("Kept as they are", self.text(b))  # and not offered again
        self.foods[1]["name"] = "fage"  # someone else since
        self.send(b, do="undo", n="1")
        self.assertIn("it does not have the name any more that Companion gave it, but “fage”", self.text(b))
        self.assertEqual([f["name"] for f in self.fake.foods], ["Olive Oil", "fage", *(n for n, _ in NAMES[2:])])
        self.assertEqual(self.saved()["renamed"], [])
        self.send(b, do="undo", n="1")
        self.assertIn("that was taken back already", self.text(b))

    def test_each_style_there_and_the_original_names_back(self):
        b = self.start()
        first = copy.deepcopy(self.fake.foods)
        for style in (*FOOD_STYLES, "upper", "lower", "all_lower", "title"):
            with self.subTest(style):
                save_changes(self.data, {"FOOD_NAMES": style})
                self.assertIn("nothing to rename" if style == "as_written" else "Foods written another way", self.text(b))
                before = self.names()
                self.rename(b)
                want = before if style == "as_written" else [(styled(n, style), p and styled(p, style)) for n, p in self.from_originals(before)]
                self.assertEqual(self.names(), want)
        self.ask(b, do="ask-restore")
        self.assertRegex(self.asked, r"Put back the original names of \d foods\?")
        self.send(b, do="restore")
        self.assertIn("Put back the original names of", self.text(b))
        self.assertEqual(self.fake.foods, first)  # every field
        self.assertIn("None has another name from Companion now", self.text(b))
        self.assertIn("Put back the original names of", self.text(b, "/history"))
        self.assertEqual(self.saved()["keep"], {})
        self.assertIn("Foods written another way", self.text(b))

    def from_originals(self, before):
        """A food that Companion renamed goes back to its first name for the next style; "Weißwurst" stays out of ``upper``."""
        return [first if a[0].casefold() == first[0].casefold() else a for a, first in zip(before, NAMES)]

    def test_twins_are_listed_and_never_renamed(self):
        b = self.start([("Olive Oil", None), ("olive oil", None), ("Leek", "Leeks"), ("Allium", "LEEKS"), ("Sugar", None)])
        page = self.text(b)
        self.assertIn("Another food has that name already", page)
        self.assertIn('href="/same-foods"', page)
        self.assertEqual(re.findall(r'name="food" value="([^"]+)"', page), [self.foods[4]["id"]])
        self.ask(b, self.foods[0])
        self.assertIn("Nothing to rename", self.text(b))
        picks = self.ask(b, self.foods[4])
        self.fake.add_food("SUGAR")  # made since the question
        self.send(b, do="rename", picks=picks)
        self.assertIn("another food has that name already", self.text(b))
        self.assertEqual(self.puts(), 0)

    def test_what_changed_since_the_question_is_left(self):
        b = self.start()
        picks = self.ask(b, *self.foods)
        self.foods[0]["name"], self.foods[1]["pluralName"] = "olives", "Fages"
        self.fake.foods.remove(self.foods[3])
        self.send(b, do="rename", picks=picks)
        page = self.text(b)
        for words in ("Olive Oil: it is called “olives” now", "Fage Yogurt: its plural is different now", "GREEK YOGURT: not in Mealie any more"):
            self.assertIn(words, page)
        self.assertEqual(self.puts(), 1)  # the Weißwurst
        save_changes(self.data, {"FOOD_NAMES": "upper"})
        self.send(b, do="rename", picks=json.dumps([{"id": self.foods[6]["id"], "name": "butter", "plural": None, "to": "Butter", "toPlural": None}]))
        self.assertIn("it would get another name now", self.text(b))
        self.assertEqual(self.foods[6]["name"], "butter")

    def test_a_made_up_form_changes_no_letters(self):
        b = self.start()
        row = {"id": self.foods[0]["id"], "name": "Olive Oil", "plural": None, "to": "poison", "toPlural": None}
        for bad in ("", "[]", "{}", "[1]", json.dumps([{**row, "more": 1}]), json.dumps([{**row, "to": None}])):
            self.send(b, do="rename", picks=bad)
            self.assertIn("different now from what you saw", self.text(b))
        self.send(b, do="rename", picks=json.dumps([row]))
        self.assertIn("it would get another name now", self.text(b))
        self.assertEqual((self.puts(), self.foods[0]["name"]), (0, "Olive Oil"))

    def test_not_this_one(self):
        b = self.start(DRY_RUN="true")  # only Companion's own data
        self.send(b, keep=self.foods[0]["id"])
        page = self.text(b)
        self.assertIn("“Olive Oil” stays as it is.", page)
        self.assertNotIn(f'name="food" value="{self.foods[0]["id"]}"', page)
        self.send(b, offer=self.foods[0]["id"])
        self.assertIn(f'name="food" value="{self.foods[0]["id"]}"', self.text(b))
        self.send(b, keep=self.foods[0]["id"]), self.send(b, keep=self.foods[1]["id"]), self.send(b, offer="all")
        self.assertEqual(self.saved()["keep"], {})
        self.send(b, keep="nothing")
        self.assertIn("not in Mealie any more", self.text(b))

    def test_kept_between_the_question_and_the_yes(self):
        b = self.start()
        picks = self.ask(b, self.foods[0])
        self.send(b, keep=self.foods[0]["id"])
        self.send(b, do="rename", picks=picks)
        self.assertIn("someone chose to keep it as it is", self.text(b))
        self.assertEqual(self.puts(), 0)

    def test_dry_run_and_stopped_writes(self):
        b = self.start()
        picks = self.ask(b, *self.foods)
        self.send(b, do="rename", picks=self.ask(b, self.foods[0]))
        for on, off in ((lambda: save_changes(self.data, {"DRY_RUN": "true"}), lambda: save_changes(self.data, {"DRY_RUN": "false"})),
                        (lambda: save_changes(self.data, {"DRY_RUN_PARTS": "ingredients"}), lambda: save_changes(self.data, {"DRY_RUN_PARTS": ""})),
                        (lambda: stop_writes(self.data, "a test", now=NOW), None)):
            on()
            for data in ({"do": "rename", "picks": picks}, {"do": "undo", "n": "1"}, {"do": "restore"}):
                self.send(b, **data)
                self.assertIn("Nothing was changed", self.text(b))
            self.assertEqual(self.puts(), 1)
            self.ask(b, *self.foods)
            self.assertNotIn("Yes, rename", self.asked)
            if off:
                off()

    def test_who_may(self):
        b = self.start()
        self.rename(b)
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.signed_in("robin")
        for rights, code in (((SEE, SETTINGS), 200), ((SEE, APPROVE, UNDO), 403)):
            self.page.people.save_person(robin, NO_ACCESS, {k: k in rights for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
            other = self.signed_in("robin")
            self.assertEqual(other.get(PAGE).status_code, code)
            self.assertEqual(other.get("/food-names/original.csv").status_code, code)
            for do in ("undo", "restore", "ask-restore"):
                self.assertEqual(other.post(PAGE, {"do": do, "n": "1"}, page="/").status_code, 403)
        self.assertEqual(self.foods[0]["name"], "olive oil")


class TroubleTests(FoodNamesTest):
    def test_the_original_names_are_on_disk_before_mealie_is_changed(self):
        b = self.start()
        seen = []
        self.fake.put_does = lambda item: seen.append(read_json(self.data / page_.ORIGINALS)["foods"])
        self.rename(b, self.foods[0])
        self.assertEqual({k: (v["name"], v["plural"], v["done"]) for k, v in seen[0].items()}, {f["id"]: (n, p, f is self.foods[0]) for f, (n, p) in zip(self.foods, NAMES)})  # all of them
        self.fake.put_does = None
        new = self.fake.add_food("Late Food")
        self.rename(b, new)
        self.assertEqual(page_.originals(self.data)[new["id"]]["name"], "Late Food")

    def test_they_can_not_be_saved_or_read(self):
        b = self.start()
        with mock.patch.object(page_, "write_json", side_effect=lambda p, d: (_ for _ in ()).throw(OSError("full")) if p.name == page_.ORIGINALS else write_json(p, d)):
            self.rename(b)
        self.assertIn("data folder", self.text(b))
        self.assertEqual(self.puts(), 0)
        picks = self.ask(b, self.foods[0])
        path = self.data / page_.ORIGINALS
        for bad in ("{", "[]", '{"foods": {"a": {"name": 1}}}'):
            path.write_text(bad)
            page = self.text(b)
            self.assertIn("can't be read, so no food is renamed", page)
            for data in ({"do": "rename", "picks": picks}, {"do": "restore"}, {"do": "ask", "food": self.foods[0]["id"]}, {"do": "ask-restore"}):
                self.send(b, **data)
                self.assertIn("can't be read", self.text(b))
            self.assertEqual((self.puts(), path.read_text()), (0, bad))  # and it stays where it is
            self.assertEqual(b.get("/food-names/original.csv").status_code, 500)

    def test_a_person_gives_another_name_in_between(self):
        b = self.start()
        self.rename(b)
        self.foods[0]["name"] = "Best Oil"
        self.ask(b, do="ask-restore")
        self.assertIn("Olive Oil: someone called it “Best Oil” since.", self.asked)
        self.rename(b, self.foods[0])
        self.assertEqual((self.foods[0]["name"], page_.originals(self.data)[self.foods[0]["id"]]["name"]), ("best oil", "Best Oil"))
        self.fake.foods.remove(self.foods[1])
        self.ask(b, do="ask-restore")
        self.assertIn("Fage Yogurt: deleted or merged in Mealie.", self.asked)
        self.send(b, do="restore")
        self.assertEqual([f["name"] for f in self.fake.foods], ["Best Oil", *(n for n, _ in NAMES[2:])])

    def test_capitals_that_a_person_gave_a_food_that_companion_never_renamed(self):
        b = self.start()
        self.rename(b, self.foods[0])
        self.foods[6]["name"] = "BUTTER"  # its saved name is "butter"
        self.send(b, do="restore")
        self.assertEqual((self.foods[0]["name"], self.foods[6]["name"]), ("Olive Oil", "BUTTER"))

    def test_cut_off_half_way_and_on_again(self):
        b = self.start()
        real, stop = page_._save, []

        def killed(client, kind, was, values):
            real(client, kind, was, values)
            stop.append(1)
            if len(stop) == 2:
                raise KeyboardInterrupt
        with mock.patch.object(page_, "_save", killed), mock.patch("threading.excepthook"):
            self.rename(b)
        done = [n for n, _ in self.names()]
        self.assertEqual(sum(a != n for a, (n, _) in zip(done, NAMES)), 2)
        self.assertEqual(len(self.saved()["renamed"][0]["items"]), 2)  # known for Undo
        self.rename(b)
        self.assertEqual(self.names()[0][0], "olive oil")
        self.send(b, do="restore")
        self.assertEqual(self.names(), NAMES)

    def test_mealie_goes_away_or_refuses(self):
        b = self.start()
        real = blanks_page._save

        def away(client, kind, was, values):
            if self.puts() >= 1:
                self.fake.put_does = None
                with mock.patch.object(type(client), "update_item", side_effect=page_.HttpError("network", "gone")), mock.patch.object(type(client), "get_item", side_effect=page_.HttpError("network", "gone")):
                    return real(client, kind, was, values)
            return real(client, kind, was, values)
        with mock.patch.object(page_, "_save", away):
            self.rename(b)
        page = self.text(b)
        self.assertIn("Renamed 1 food. Mealie could not be read after", page)
        self.assertIn("Renamed 1 food", self.text(b, "/history"))
        self.send(b, do="undo", n="1")
        self.assertEqual(self.names(), NAMES)
        with mock.patch("companion.mealie.MealieClient.update_item", side_effect=page_.HttpError("forbidden", "no", status=403)):
            self.send(b, offer="all")
            self.rename(b)
        self.assertRegex(self.text(b), r"Nothing was changed\. Mealie did not save “[^”]+” \(403\)")
        self.assertEqual(self.names(), NAMES)

    def test_mealie_gives_another_name_back(self):
        b = self.start()
        self.fake.put_does = lambda item: item.update(name="oLIVE oil") if item["name"] == "olive oil" else None
        self.rename(b, self.foods[0], self.foods[1])
        page = self.text(b)
        self.assertIn("Renamed 1 food.", page)
        self.assertIn("Mealie did not save “Olive Oil”", page)
        self.assertIn("Mealie did not take it before", page)
        self.fake.put_does = None
        self.send(b, do="restore")
        self.assertEqual(self.names(), NAMES)

    def test_something_else_changes_too(self):
        for field, value in (("description", "x"), ("extras", {"a": "C"}), ("labelId", None), ("householdsWithIngredientFood", []), ("aliases", [])):
            with self.subTest(field):
                b = self.start()
                self.fake.put_does = lambda item: item.update({field: value})
                self.rename(b, self.foods[0], self.foods[1])
                self.fake.put_does = None
                page = self.text(b)
                self.assertIn("is different after it was saved: " + field, page)
                self.assertLess(sum(n == styled(n, "lower") for n, _ in self.names()[:2]), 2)  # it ended there

    def test_the_same_lock_as_a_merge_and_the_recipes(self):
        b = self.start()
        with mock.patch.object(blanks_page, "LOCK_WAIT", 0.05), write_lock(self.data, timeout=1):
            self.rename(b)
        self.assertIn("Companion is busy with a recipe", self.text(b))
        with mock.patch.object(merge, "open_record", return_value={"x": 1}):
            self.rename(b)
        self.assertIn("A merge has to be looked at first", self.text(b))
        with mock.patch.object(server, "question", return_value="Is it the same Mealie?"):
            self.assertIn("Is it the same Mealie?", self.text(b))
        self.assertEqual(self.puts(), 0)

    def test_stop(self):
        b = self.start()
        self.fake.put_does = lambda item: self.page.jobs.of(page_.JOB).about.update(stop=True)
        self.rename(b)
        self.assertIn("Renamed 1 food. Stopped, as you asked.", self.text(b))

    def test_the_download(self):
        b = self.start([("Olive Oil", "Olive Oils"), ("=1+1 Mix", None)])
        self.rename(b)
        r = b.get("/food-names/original.csv")
        self.assertEqual((r.status_code, r.headers["Content-Type"]), (200, "text/csv; charset=utf-8"))
        self.assertIn("Olive Oil,Olive Oils,", r.text)
        self.assertIn("'=1+1 Mix", r.text)

    def test_five_thousand_foods(self):
        b = self.start([(f"Food Number {n:04d}", None) for n in range(5000)])
        began = time.monotonic()
        page = self.text(b)
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("5000 foods.", page)
        self.assertEqual(page.count('name="food"'), 100)
        self.assertEqual(self.fake.count("GET", "/api/food/"), 0)
        ids = re.findall(r'name="food" value="([^"]+)"', self.text(b, PAGE + "?show=500"))
        self.assertEqual(len(ids), 500)
        r = b.post(PAGE, {"do": "ask", "food": ids})
        self.assertIn("Rename 500 foods?", r.text)
        picks = html.unescape(re.search(r'name="picks" value="([^"]*)"', r.text)[1])
        with mock.patch.object(type(self.page), "rename_foods") as job:
            self.assertEqual(b.post(PAGE, {"do": "rename", "picks": picks}).status_code, 303)  # not too big a form
        self.assertEqual(len(job.call_args[0][1]), 500)


if __name__ == "__main__":
    import unittest
    unittest.main()
