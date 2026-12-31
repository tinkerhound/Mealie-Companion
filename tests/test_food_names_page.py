"""The page Names of foods: only capitals change, the original names are saved first, and everything can be put back."""

import copy
import html
import http.client
import io
import json
import re
import time
from datetime import timedelta
from unittest import mock

from companion import background, backup, commands, mealie_backup, merge, server, settings
from companion.config import save_changes
from companion.food_case import styled
from companion.loop import Companion
from companion.options import BY_KEY, FOOD_STYLES
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, UNDO, person_mark
from companion.state import stop_writes, write_lock
from companion.store import read_json, write_json
from companion.web import blanks_page, food_names_page as page_
from companion.web.server import WebServer
from tests import test_web
from tests.test_loop import Recorder
from tests.test_web import NOW, WebTest, load_saved

PAGE = "/food-names"
NAMES = [("Olive Oil", None), ("Fage Yogurt", "Fage Yogurts"), ("SunButter", None), ("GREEK YOGURT", None), ("crème Zorba", None), ("Weißwurst", "Weißwürste"), ("butter", None)]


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

    def put_back(self, b):
        return self.send(b, do="restore", picks=self.ask(b, do="ask-restore"))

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
        self.assertEqual(self.names(), [("olive oil", None), ("fage yogurt", "fage yogurts"), ("SunButter", None), ("Greek yogurt", None), ("crème Zorba", None), ("weißwurst", "weißwürste"), ("butter", None)])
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
        self.put_back(b)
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
        self.put_back(b)
        self.assertEqual([f["name"] for f in self.fake.foods], ["Best Oil", *(n for n, _ in NAMES[2:])])

    def test_capitals_that_a_person_gave_a_food_that_companion_never_renamed(self):
        b = self.start()
        self.rename(b, self.foods[0])
        self.foods[6]["name"] = "BUTTER"  # its saved name is "butter"
        self.put_back(b)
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
        self.put_back(b)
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
        self.put_back(b)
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
        ids = re.findall(r'name="food" value="([^"]+)"', self.text(b, PAGE + "?show=300"))
        self.assertEqual(len(ids), 300)
        r = b.post(PAGE, {"do": "ask", "food": ids})
        self.assertIn("Rename 300 foods?", r.text)
        picks = html.unescape(re.search(r'name="picks" value="([^"]*)"', r.text)[1])
        with mock.patch.object(type(self.page), "rename_foods") as job:
            self.assertEqual(b.post(PAGE, {"do": "rename", "picks": picks}).status_code, 303)  # not too big a form
        self.assertEqual(len(job.call_args[0][1]), 300)

class ByItselfTests(FoodNamesTest):
    """RENAME_FOODS: the service does it."""
    form, save = (vars(test_web.SettingsTests)[k] for k in ("form", "save"))

    def start(self, names=NAMES, **env):
        b = super().start(names, **{"RENAME_FOODS": "true", **env})
        self.moment = NOW
        config = load_saved(self.data)
        self.loop = Companion(config, self.page._client(self.fake.url, config.token), notifier=Recorder(), now=lambda: self.moment, backup_run=lambda work: work())
        return b

    def cycle(self, minutes=11):
        self.moment += timedelta(minutes=minutes)
        self.loop.cycle()

    def set(self, **changes):
        save_changes(self.data, changes)
        with mock.patch("companion.settings.age", return_value=9):
            self.cycle(0)

    def many(self, n=21, **env):
        return self.start([(f"Food Number {x:03d}", None) for x in range(n)], **env)

    def test_off_and_as_written_do_nothing(self):
        for env in ({"RENAME_FOODS": "false"}, {"FOOD_NAMES": "as_written"}):
            self.start(**env)
            gets = self.fake.count("GET", "/api/foods")
            self.cycle()
            self.assertEqual((self.names(), self.fake.count("GET", "/api/foods") - gets, (self.data / page_.ORIGINALS).exists()), (NAMES, 0, False))
        self.assertIs(BY_KEY["RENAME_FOODS"].default, False)

    def test_those_there_and_later_ones(self):
        b = self.start()
        self.cycle()
        self.assertEqual(self.names()[0], ("olive oil", None))
        puts = self.puts()
        history = self.text(b, "/history")
        for words in ("Renamed 4 foods", "by Companion"):
            self.assertIn(words, history)
        late = self.fake.add_food("Late Import")
        self.cycle(1)
        self.assertEqual(late["name"], "Late Import")  # not at every check
        self.cycle()
        self.assertEqual((late["name"], self.puts()), ("late import", puts + 1))
        page = self.text(b)
        self.assertIn("Companion renames foods by itself", page)
        self.send(b, do="undo", n="2")
        self.cycle(), self.cycle()
        self.assertEqual(late["name"], "Late Import")  # what a person took back stays
        self.assertEqual(self.text(b, "/history").count("Renamed 1 food"), 1)

    def test_a_quiet_check_asks_for_one_list(self):
        self.start([(f"food number {n}", None) for n in range(5000)])
        self.cycle(0)
        before = len(self.fake.requests)
        began = time.monotonic()
        self.cycle()
        self.assertLess(time.monotonic() - began, 5)
        foods = [r for r in self.fake.requests[before:] if "food" in str(r)]
        self.assertLessEqual(len(foods), 60)  # pages of the list, none for one food
        self.assertFalse([r for r in foods if "/food/" in str(r).replace("/foods", "")] and self.puts())
        self.assertFalse((self.data / page_.ORIGINALS).exists())

    def test_dry_run_and_stopped(self):
        b = self.start(DRY_RUN="true")
        for changes in ({"DRY_RUN": "true"}, {"DRY_RUN": "false", "DRY_RUN_PARTS": "ingredients"}):
            self.set(**changes)
            page = self.text(b)
            self.assertIn("The dry run is on, so nothing is changed in Mealie. Companion would rename 4 foods: ", page)
            self.assertEqual((self.names(), self.fake.count("PUT")), (NAMES, 0))
        self.set(DRY_RUN_PARTS="")
        self.assertEqual(self.names()[0][0], "olive oil")
        self.assertNotIn("would rename", self.text(b))
        b = self.start()
        stop_writes(self.data, "a test", now=NOW)
        self.cycle()
        self.assertEqual(self.names(), NAMES)

    def test_not_this_one_twins_and_what_mealie_did_not_take(self):
        b = self.start([("Olive Oil", None), ("Sugar", None), ("SUGAR", None), ("Leek", None), ("Flour", None)])
        self.send(b, keep=self.foods[0]["id"])
        self.fake.put_does = lambda item: item.update(name="LEEK") if item["name"] == "leek" else None
        self.cycle()
        want = ["Olive Oil", "Sugar", "SUGAR", "LEEK", "flour"]
        self.assertEqual([n for n, _ in self.names()], want)
        self.assertIn("Mealie did not save “Leek”", self.text(b))
        puts = self.puts()
        self.cycle(), self.cycle()
        self.assertEqual(([n for n, _ in self.names()], self.puts()), (want, puts))  # never again and again
        self.fake.put_does = None
        self.foods[4]["name"] = "Flour"  # by hand in Mealie: no tug of war
        self.cycle()
        self.assertEqual(self.foods[4]["name"], "Flour")

    def test_a_big_rename_needs_a_backup_that_opens(self):
        b = self.many()
        with mock.patch.object(mealie_backup, "opened_backup_there", return_value=False), mock.patch.object(mealie_backup, "backup_now", return_value=mealie_backup.Outcome(mealie_backup.FAILED, "No room left.")) as made:
            self.cycle(), self.cycle()
            self.assertEqual(made.call_count, 1)  # not at every check
            self.assertEqual(self.puts(), 0)
            page = self.text(b)
            self.assertIn("21 foods wait for a new name. Companion first needs a backup of Mealie that opens. No room left.", page)
            self.cycle(61)
            self.assertEqual(made.call_count, 2)
        self.cycle(61)
        self.cycle(1)
        self.assertIn("a backup of Mealie that opens. Companion's Mealie user is not an admin", self.text(b))
        self.fake.user["admin"], good, self.fake.backup_file = True, self.fake.backup_file, b"junk"
        self.cycle(61)
        self.assertEqual((len(self.fake.backups), self.puts()), (1, 0))  # one that does not open is none
        self.fake.backup_file = good
        self.cycle(61)
        self.assertEqual(len(self.fake.backups), 2)
        self.assertEqual(self.puts(), 21)
        self.assertNotIn("wait for a new name", self.text(b))

    def waiting(self, n=21, why="Not an admin.", **env):
        """The service waits: no backup of Mealie, and none is coming."""
        b = self.many(n, **env)
        failed = mock.patch.object(mealie_backup, "backup_now", return_value=mealie_backup.Outcome(mealie_backup.FAILED, why))
        failed.start(), self.addCleanup(failed.stop)
        self.cycle(), self.cycle(1)
        return b

    def test_go_on_without_a_backup_once(self):
        b = self.waiting()
        page = self.text(b)
        self.assertIn("21 foods wait for a new name. Companion first needs a backup of Mealie that opens. Not an admin.", page)
        self.assertIn('value="ask-bare"', page)
        picks = self.ask(b, do="ask-bare")
        for words in ("Rename 21 foods without a backup of Mealie?", "Not an admin.", "only cover the names of these foods", "this one time", "Food Number 020", "Yes, rename without a backup"):
            self.assertIn(words, self.asked)
        self.assertEqual(self.puts(), 0)
        self.send(b, do="rename-bare", picks=picks)
        self.assertEqual((self.puts(), self.names()[20]), (21, ("food number 020", None)))
        page = self.text(b)
        self.assertIn("Renamed 21 foods.", page)
        for words in ("wait for a new name", 'value="ask-bare"'):
            self.assertNotIn(words, page)
        self.assertIn("Without a backup of Mealie, as chosen on the page.", self.text(b, "/history"))
        self.cycle()
        self.set(FOOD_NAMES="upper")  # and the next time it waits again, also after a restart
        self.assertEqual(self.puts(), 21)
        self.loop = Companion(load_saved(self.data), self.loop.client, notifier=Recorder(), now=lambda: self.moment, backup_run=lambda work: work())
        self.cycle(), self.cycle()
        self.assertEqual(self.puts(), 21)
        self.assertIn("21 foods wait for a new name", self.text(b))
        self.send(b, do="undo", n="1")
        self.assertEqual(self.names()[0], ("Food Number 000", None))

    def test_without_a_backup_is_refused(self):
        b = self.waiting()
        picks = self.ask(b, do="ask-bare")

        def refused(why, picks=picks, by=b):
            self.assertNotIn("without a backup of Mealie?", html.unescape(b.post(PAGE, {"do": "ask-bare"}, page=PAGE).text)) if picks and why != "changed" else None
            self.send(by, do="rename-bare", picks=picks)
            self.assertIn({"changed": page_.DIFFERENT}.get(why, why), self.text(by))
            self.assertEqual(self.puts(), 0)
        for wrong in ("", "x"):
            refused("changed", wrong)
        self.foods[0]["name"] = "Another Name"  # since the question
        refused("changed")
        self.foods[0]["name"] = "Food Number 000"
        save_changes(self.data, {"DRY_RUN": "true"})
        refused("The dry run is on")
        save_changes(self.data, {"DRY_RUN": "false"})
        background.stop(self.data, "Alex", NOW)
        refused("Companion is stopped. Press Continue on Home first.")
        background.go_on(self.data)
        save_changes(self.data, {"RENAME_FOODS": "false"})
        self.assertNotIn('value="ask-bare"', self.text(b))
        refused("“Rename foods by itself” is off.")
        save_changes(self.data, {"RENAME_FOODS": "true"})
        with mock.patch.object(mealie_backup, "running", return_value=True):
            refused("A backup of Mealie is being made now")
        with mock.patch.object(mealie_backup, "opened_backup_there", return_value=True):
            refused("There is a good backup of Mealie now")
        self.send(b, keep=self.foods[0]["id"])
        refused("20 foods or fewer need no backup")
        self.send(b, offer="all")
        self.assertEqual(b.raw_post(PAGE, {"do": "rename-bare", "picks": picks}).status_code, 400)  # no form token
        self.page.people.start_in("look")
        for do in ("ask-bare", "rename-bare"):
            self.assertEqual(self.signed_in("robin").post(PAGE, {"do": do, "picks": picks}, page="/").status_code, 403)
        self.assertEqual(self.puts(), 0)
        self.send(b, do="rename-bare", picks=picks)  # and the same one is fine when all is well
        self.assertEqual(self.puts(), 21)

    def test_no_button_when_nothing_failed(self):
        b = self.many()
        self.assertNotIn('value="ask-bare"', self.text(b))
        self.send(b, do="rename-bare", picks="x")
        self.assertIn("does not wait for a backup of Mealie now", self.text(b))
        self.loop.backups = mock.Mock(run=lambda work: None)  # still busy with it
        self.cycle()
        page = self.text(b)
        self.assertIn("It is being made now.", page)
        self.assertNotIn('value="ask-bare"', page)
        self.assertEqual(self.puts(), 0)

    def test_stop_and_switching_off_end_it(self):
        for change, why in ((lambda: background.stop(self.data, "Alex", NOW), "Companion is stopped."), (lambda: save_changes(self.data, {"RENAME_FOODS": "false"}), "is off"), (lambda: save_changes(self.data, {"DRY_RUN": "true"}), "The dry run is on")):
            b, puts = self.waiting(), self.puts()
            picks = self.ask(b, do="ask-bare")
            self.fake.put_does = lambda item: change() and None
            self.send(b, do="rename-bare", picks=picks)
            self.fake.put_does = None
            self.assertEqual(self.puts() - puts, 1)
            self.assertIn(why, self.text(b, "/history"))
            background.go_on(self.data)
            save_changes(self.data, {"RENAME_FOODS": "true", "DRY_RUN": "false"})

    def test_stopped_halfway_the_rest_waits_again(self):
        for total, after in ((21, 1), (45, 25), (23, 2)):
            with self.subTest(total=total, after=after):
                b, puts = self.waiting(total), self.puts()
                picks = self.ask(b, do="ask-bare")
                self.fake.put_does = lambda item: b.post(PAGE, {"do": "stop"}, page=PAGE) and None if self.puts() - puts >= after else None
                self.send(b, do="rename-bare", picks=picks)
                self.fake.put_does = None
                self.assertIn("The rest waits for a backup of Mealie again.", self.text(b))
                self.assertIn(f"{total - after} foods wait for a new name.", self.text(b))  # at once, not only after the next check
                self.loop = Companion(load_saved(self.data), self.loop.client, notifier=Recorder(), now=lambda: self.moment, backup_run=lambda work: work())
                self.cycle(), self.cycle(61), self.cycle(1)
                self.assertEqual(self.puts() - puts, after)  # 20 or fewer, and still not by itself
                left = total - after
                self.assertIn(f"{left} foods wait for a new name.", self.text(b))
                self.send(b, do="rename-bare", picks=self.ask(b, do="ask-bare"))  # a new yes is for all of them
                self.assertEqual(self.puts() - puts, total)
                self.assertNotIn('value="ask-bare"', self.text(b))
                self.assertEqual(page_.load(self.data)["wait"], [])

    def later(self):
        self.cycle(61), self.cycle(61), self.cycle(1)

    def test_noted_before_the_first_one_so_a_kill_or_a_full_disk_changes_nothing(self):
        b, real, full = self.waiting(25), page_.write_json, []
        picks = self.ask(b, do="ask-bare")

        def put(item):
            if self.puts() == 1:
                self.assertEqual(len(page_.load(self.data)["wait"]), 25)
            full.extend([1] * (self.puts() >= 10))

        def write(*args, **more):
            if full:
                raise OSError("No space left")
            return real(*args, **more)
        self.fake.put_does = put
        with mock.patch.object(page_, "write_json", write):
            self.send(b, do="rename-bare", picks=picks)
        self.fake.put_does, puts = None, self.puts()
        self.assertLess(puts, 25)
        self.later()
        self.assertEqual(self.puts(), puts)

    def test_those_that_mealie_refused_and_other_foods_in_between(self):
        b = self.waiting(25)
        picks = self.ask(b, do="ask-bare")
        self.fake.fail_next("PUT", "/api/foods/", 500, 15)
        self.send(b, do="rename-bare", picks=picks)
        self.fake.faults.clear()
        rest = [f for f in self.foods if f["name"].startswith("Food")]
        self.assertEqual(len(rest), 15)
        self.later()
        self.assertEqual(len([f for f in self.foods if f["name"].startswith("Food")]), 15)
        for f in rest:
            self.send(b, keep=f["id"])
        self.fake.add_food("Late Import")
        self.later()  # one new food needs no backup, and says nothing about the others
        self.assertIn("late import", [f["name"] for f in self.fake.foods])
        self.send(b, offer="all")
        self.later()
        self.assertEqual(len([f for f in self.foods if f["name"].startswith("Food")]), 15)

    def test_the_rest_goes_on_with_a_backup_or_by_hand(self):
        b = self.waiting()
        picks = self.ask(b, do="ask-bare")
        self.fake.put_does = lambda item: b.post(PAGE, {"do": "stop"}, page=PAGE) and None if self.puts() >= 18 else None
        self.send(b, do="rename-bare", picks=picks)
        self.fake.put_does = None
        self.send(b, do="rename", picks=self.ask(b, self.foods[20]))
        self.assertEqual(self.puts(), 19)
        self.cycle(61)
        self.assertEqual(self.puts(), 19)
        with mock.patch.object(mealie_backup, "opened_backup_there", return_value=True):
            self.cycle(61)
        self.assertEqual(self.puts(), 21)
        self.assertEqual(page_.load(self.data)["wait"], [])
        self.foods[0]["name"] = "Another Food"  # after that, a few need no backup, as always
        self.cycle(61)
        self.assertEqual(self.puts(), 22)

    def test_twenty_need_none(self):
        self.many(20)
        self.cycle()
        self.assertEqual((self.puts(), self.fake.backups), (20, []))

    def test_switched_off_or_stopped_while_it_renames(self):
        for change in (lambda: save_changes(self.data, {"RENAME_FOODS": "false"}), lambda: save_changes(self.data, {"FOOD_NAMES": "title"}), lambda: save_changes(self.data, {"DRY_RUN": "true"}), self.halt):
            b, puts = self.start(), self.puts()
            self.fake.put_does = lambda item: change()
            self.cycle()
            self.fake.put_does = None
            self.assertEqual(self.puts() - puts, 1)
            self.assertIn("Renamed 1 food", self.text(b, "/history"))
            save_changes(self.data, {"RENAME_FOODS": "true", "FOOD_NAMES": "lower", "DRY_RUN": "false"})

    def halt(self):
        self.loop.stop.set()

    def test_mealie_away_and_damaged_files(self):
        b = self.start()
        with mock.patch.object(type(self.loop.client), "list_foods", side_effect=page_.HttpError("network", "gone")):
            self.cycle()
        self.assertEqual(self.names(), NAMES)
        (self.data / page_.ORIGINALS).write_text("{")
        self.cycle()
        self.assertEqual((self.names(), (self.data / page_.ORIGINALS).read_text()), (NAMES, "{"))
        self.assertIn("can't be read, so no food is renamed", self.text(b))
        (self.data / page_.ORIGINALS).unlink()
        self.cycle()
        self.assertEqual(self.names()[0][0], "olive oil")

    def test_no_right_to_manage_foods(self):
        b = self.start()
        with mock.patch("companion.mealie.MealieClient.update_item", side_effect=page_.HttpError("forbidden", "no", status=403)):
            self.cycle(), self.cycle()
        self.assertIn("(403)", self.text(b))
        self.assertNotIn("No food was renamed", self.text(b, "/history"))
        self.cycle()
        self.assertEqual(self.names()[0][0], "olive oil")

    def test_the_original_names_back_switch_it_off(self):
        b = self.start()
        self.cycle()
        self.ask(b, do="ask-restore")
        self.assertIn("is switched off too", self.asked)
        self.put_back(b)
        self.assertEqual((self.names(), load_saved(self.data).rename_foods), (NAMES, False))
        with mock.patch("companion.settings.age", return_value=9):
            self.cycle()
        self.assertEqual(self.names(), NAMES)
        self.set(RENAME_FOODS="true")  # and on again works
        self.assertEqual(self.names()[0][0], "olive oil")

    def test_each_style_and_back(self):
        self.start()
        for style in ("upper", "title", "all_lower", "sentence", "lower"):
            before = self.names()
            self.set(FOOD_NAMES=style)
            self.cycle()
            first = [f if a[0].casefold() == f[0].casefold() else a for a, f in zip(before, NAMES)]
            self.assertEqual(self.names(), [(styled(n, style), p and styled(p, style)) for n, p in first], style)

    # --- a row that was only asked, an error of Mealie, a file that is gone --------------------------------------

    def test_a_put_that_did_not_happen_is_no_rename(self):
        real = blanks_page._save

        def killed(client, kind, was, values):
            raise KeyboardInterrupt

        def answers(error):
            def save(client, kind, was, values):
                with mock.patch.object(type(client), "update_item", side_effect=error):
                    return real(client, kind, was, values)
            return save
        for save in (killed, answers(page_.HttpError("forbidden", "no", status=403)), answers(page_.HttpError("rate_limited", "slow", status=429)), answers(page_.HttpError("network", "gone"))):
            for name in (page_.FILE, page_.ORIGINALS):  # each round anew
                (self.data / name).unlink(missing_ok=True)
            b = self.start()
            with mock.patch.object(page_, "_save", save):
                try:
                    self.cycle()
                except KeyboardInterrupt:
                    pass
            self.assertEqual([[i["done"] for i in x["items"]] for x in self.saved()["renamed"]], [[False]])
            self.assertNotIn("Renamed by Companion", self.text(b))
            self.assertEqual(self.names(), NAMES)
            self.cycle()
            self.assertEqual([n for n, _ in self.names()], [styled(n, "lower") for n, _ in NAMES])
            self.assertTrue(all(i["done"] for x in self.saved()["renamed"] for i in x["items"]))
            self.assertEqual(self.text(b).count('aria-label="Undo for'), sum(styled(n, "lower") != n for n, _ in NAMES))

    def test_a_put_that_did_happen_unseen_is_done(self):
        b, real = self.start([("Olive Oil", None)]), blanks_page._save

        def killed(*args):
            real(*args)
            raise KeyboardInterrupt
        with mock.patch.object(page_, "_save", killed), self.assertRaises(KeyboardInterrupt):
            self.cycle()
        self.assertIn("Renamed by Companion", self.text(b))
        self.cycle()
        self.assertEqual(([i["done"] for x in self.saved()["renamed"] for i in x["items"]], self.puts()), ([True], 1))
        self.send(b, do="undo", n="1")
        self.assertEqual(self.names(), [("Olive Oil", None)])

    def test_an_asked_row_does_not_cost_the_undo_of_the_one_before(self):
        b = self.start([("Olive Oil", None)])
        self.cycle()
        with mock.patch("companion.mealie.MealieClient.update_item", side_effect=page_.HttpError("network", "gone")):
            self.set(FOOD_NAMES="upper")
            self.cycle()
        self.send(b, do="undo", n="1")
        self.assertEqual(self.names(), [("Olive Oil", None)])

    def test_after_errors_on_one_food_it_tries_once_a_day(self):
        b = self.start([("Leek", None), ("Olive Oil", None)])
        client, tried = type(self.loop.client), []
        real = client.update_item

        def update(me, kind, item):
            if item["name"] == "leek":
                tried.append(self.moment)
                raise page_.HttpError("server", "oops", status=500)
            return real(me, kind, item)
        with mock.patch.object(client, "update_item", update):
            for _ in range(60):
                self.cycle()
                if len(tried) < 3:
                    self.assertNotIn("Mealie did not take the new name of these", self.text(b))
        self.assertEqual(self.names(), [("Leek", None), ("olive oil", None)])
        gaps = [b - a for a, b in zip(tried, tried[1:])]
        self.assertEqual(len(tried), 3)
        self.assertTrue(timedelta(minutes=30) <= gaps[0] < gaps[1] and gaps[1] >= timedelta(hours=3))
        self.assertIn('Mealie did not take the new name of these: <span class="strong">Leek</span>', self.text(b))
        self.cycle(24 * 60)  # Mealie is well again, and nobody did anything
        self.assertEqual(self.names()[0][0], "leek")
        self.assertNotIn("Mealie did not take the new name of these", self.text(b))

    def test_one_error_is_got_over(self):
        self.start([("Leek", None)])
        with mock.patch("companion.mealie.MealieClient.update_item", side_effect=page_.HttpError("server", "oops", status=500)):
            self.cycle()
        self.cycle(31)
        self.assertEqual(self.names()[0][0], "leek")

    def test_only_what_the_question_showed_is_put_back(self):
        b = self.start([("Olive Oil", None), ("Leek", None)], RENAME_FOODS="false")
        self.rename(b, self.foods[0])
        mark = self.ask(b, do="ask-restore")
        self.assertIn("name of 1 food?", self.asked)
        self.rename(b, self.foods[1])
        save_changes(self.data, {"RENAME_FOODS": "true"})
        for bad in (mark, "", "x"):
            self.send(b, do="restore", picks=bad)
            self.assertIn("the list is different now from what you saw. Please look again", self.text(b))
            self.assertEqual((self.names(), load_saved(self.data).rename_foods), ([("olive oil", None), ("leek", None)], True))
        self.put_back(b)
        self.assertEqual(self.names(), [("Olive Oil", None), ("Leek", None)])

    def test_the_original_names_are_gone(self):
        b = self.start()
        self.cycle()
        self.set(FOOD_NAMES="upper")
        self.cycle()  # the row in the history says "olive oil" is the name of before: that one is from Companion
        self.assertEqual(self.names()[0][0], "OLIVE OIL")
        (self.data / page_.ORIGINALS).unlink()
        self.assertIn("is gone from Companion's data folder", self.text(b))
        self.assertIn("Olive Oil", b.get("/food-names/original.csv").text)
        late = self.fake.add_food("Late Import")
        self.cycle()
        saved = page_.originals(self.data)
        self.assertEqual({f["id"]: (saved[f["id"]]["name"], saved[f["id"]]["plural"]) for f in self.foods}, {f["id"]: x for f, x in zip(self.foods, NAMES)})
        self.assertIn("Companion made it again", self.text(b))
        self.put_back(b)
        self.assertEqual((self.names()[:-1], late["name"]), (NAMES, "Late Import"))

    def test_a_damaged_list_of_kept_foods_stops_it(self):
        b = self.start()
        b.post(PAGE, {"keep": self.foods[0]["id"]})
        path = self.data / page_.FILE
        good = path.read_text()
        for bad in ("{", "[]", '{"renamed": 1}'):
            path.write_text(bad)
            self.cycle()
            self.rename(b)
            self.assertEqual((self.names(), path.read_text()), (NAMES, bad))
            self.assertIn("so no food is renamed: it could be one that you chose to keep", self.text(b))
        path.write_text(good)
        self.cycle()
        self.assertEqual(self.names()[0], NAMES[0])
        self.assertNotEqual(self.names(), NAMES)

    def test_both_files_gone_is_said(self):
        b = self.start([("Olive Oil", None)])
        self.cycle()
        for name in (page_.ORIGINALS, page_.FILE):
            (self.data / name).unlink()
        self.set(FOOD_NAMES="upper")
        self.cycle()
        self.assertEqual(self.names(), [("OLIVE OIL", None)])
        self.assertIn("some can be names that Companion gave", self.text(b))

    def test_a_first_rename_says_nothing_about_lost_files(self):
        b = self.start()
        self.cycle()
        self.assertNotIn("some can be names that Companion gave", self.text(b))
        self.assertNotIn("made it again", self.text(b))

    def test_a_plural_added_by_hand_later_comes_back_too(self):
        b = self.start([("Olive Oil", None)], FOOD_NAMES="upper")
        self.cycle()
        self.foods[0]["pluralName"] = "Olive Oils"
        self.cycle()
        self.assertEqual(self.names(), [("OLIVE OIL", "OLIVE OILS")])
        self.put_back(b)
        self.assertEqual(self.names(), [("Olive Oil", "Olive Oils")])

    def test_enter_in_the_list_does_not_keep_a_food(self):
        form = re.search(r'<form class="card".*?</form>', b_text := self.text(self.start(RENAME_FOODS="false")), re.S)[0]
        self.assertIn('name="food"', form)
        own = [x for x in re.findall(r"<button[^>]*>", form) if "form=" not in x]
        self.assertEqual([re.search(r'value="(.*?)"', x)[1] for x in own], ["ask"])
        self.assertIn('<form id="not-this-one"', b_text)

    def test_an_update_and_an_old_backup_rename_nothing(self):
        b = self.start(RENAME_FOODS="false", CREATE_FOODS="true")
        path = settings.settings_path(self.data)
        path.write_text("".join(line for line in path.read_text().splitlines(True) if "FOOD_NAMES" not in line and "RENAME_FOODS" not in line))
        config = load_saved(self.data)
        self.assertEqual((config.create_foods, config.food_names, config.rename_foods), ("any", "lower", False))
        self.cycle(), self.cycle()
        self.assertEqual((self.names(), self.puts()), (NAMES, 0))
        old = json.loads(backup.as_file(backup.make(self.data, config)))
        for key in ("FOOD_NAMES", "RENAME_FOODS"):
            old["settings"].pop(key, None)
        self.rename(b)
        saved = (self.data / page_.ORIGINALS).read_bytes()
        self.set(FOOD_NAMES="title", RENAME_FOODS="true")
        plan = backup.plan(self.data, load_saved(self.data), backup.read(json.dumps(old).encode()))
        self.assertEqual(plan.problems, {})
        backup.restore(self.data, plan, set(plan.lines))
        load_saved(self.data)
        self.assertEqual(json.loads(saved)["foods"].keys(), json.loads((self.data / page_.ORIGINALS).read_bytes())["foods"].keys())
        self.put_back(b)
        self.assertEqual(self.names(), NAMES)

    def test_saving_the_setting_asks_first(self):
        b = self.start(names=[*NAMES, ("Sugar", None), ("sugar", None)], RENAME_FOODS="false")
        r = self.save(b, "parsing", RENAME_FOODS="true")
        for words in ("Rename foods by itself?", "4 of the 9 foods in Mealie get another name", "1 more has a twin and stays as it is"):
            self.assertIn(words, html.unescape(r.text))
        self.assertFalse(load_saved(self.data).rename_foods)
        self.assertEqual(self.save(b, "parsing", RENAME_FOODS="true", confirm="yes").status_code, 303)
        self.assertTrue(load_saved(self.data).rename_foods)
        self.assertIn("Rename foods by itself?", self.save(b, "parsing", FOOD_NAMES="upper").text)
        self.assertEqual(self.save(b, "parsing", DONE_TAG="Done").status_code, 303)  # nothing to ask
        self.assertIn("Food names too:", self.save(b, "parsing", FOOD_NAMES="upper", BACKFILL="true").text)
        self.assertEqual(self.save(b, "parsing", FOOD_NAMES="as_written").status_code, 303)
        with mock.patch("companion.mealie.MealieClient.list_foods", side_effect=page_.HttpError("network", "gone")):
            self.assertIn("say now how many foods", html.unescape(self.save(b, "parsing", FOOD_NAMES="title").text))

    def test_restoring_settings_says_how_many_first(self):
        b = self.start(names=[*NAMES, ("Sugar", None), ("sugar", None)], RENAME_FOODS="false")

        def look(**settings):
            raw = json.dumps({**json.loads(b.get("/backup/file").data), "settings": settings}).encode()
            b.post("/backup", {"do": "look", "file": (io.BytesIO(raw), "backup.json")}, content_type="multipart/form-data")
            return self.text(b, "/backup")
        for on in ("true", "yes"):
            page = look(RENAME_FOODS=on)
            for words in ("Restore this backup?", "With these settings Companion renames foods by itself. 4 of the 9 foods in Mealie get another name", "1 more has a twin"):
                self.assertIn(words, page)
        with mock.patch("companion.mealie.MealieClient.list_foods", side_effect=page_.HttpError("network", "gone")):
            self.assertIn("say now how many foods", self.text(b, "/backup"))
        self.assertIn("5 of the 9 foods in Mealie get another name", look(RENAME_FOODS="true", MY_FOOD_NAMES="buTTer"))
        for quiet in ({"MY_FOOD_NAMES": "buTTer"}, {"FOOD_NAMES": "title"}, {"RENAME_FOODS": "true", "FOOD_NAMES": "as_written"}, {"DONE_TAG": "Done"}):
            self.assertNotIn("renames foods by itself.", look(**quiet))
        self.assertFalse(load_saved(self.data).rename_foods)
        self.assertEqual(self.puts(), 0)
        self.set(RENAME_FOODS="true")
        self.assertIn("get another name", look(RENAME_FOODS="true", FOOD_NAMES="upper"))  # another style, while it is on
        self.assertIn("1 of the 9 foods in Mealie gets another name", look(RENAME_FOODS="true", MY_FOOD_NAMES="buTTer"))
        self.assertIn("This part can't be restored", look(RENAME_FOODS="true", MY_FOOD_NAMES="Fage, FAGE"))

    def test_my_own_names(self):
        b = self.start()
        self.cycle()
        self.assertEqual(self.names()[1], ("fage yogurt", "fage yogurts"))
        r = self.save(b, "parsing", MY_FOOD_NAMES="Fage, FAGE")
        self.assertEqual(r.status_code, 400)
        self.assertIn("has both 'Fage' and 'FAGE'", html.unescape(r.text))
        r = html.unescape(self.save(b, "parsing", MY_FOOD_NAMES="Fage, Club House").text)
        self.assertIn("Rename foods by itself?", r)
        self.assertIn("1 of the 7 foods in Mealie gets another name", r)
        self.assertEqual(load_saved(self.data).my_food_names, "")
        self.assertEqual(self.save(b, "parsing", MY_FOOD_NAMES="Fage, Club House", confirm="yes").status_code, 303)
        raw = json.loads(b.get("/backup/file").data)
        self.assertEqual(raw["settings"]["MY_FOOD_NAMES"], "Fage, Club House")
        self.set()
        self.cycle()
        self.assertEqual(self.names()[1], ("Fage yogurt", "Fage yogurts"))
        puts = self.puts()
        self.cycle()
        self.assertEqual(self.puts(), puts)
        self.put_back(b)
        self.assertEqual(self.names(), NAMES)

    def test_own_names_changed_between_the_question_and_the_yes(self):
        b = self.start(RENAME_FOODS="false")
        picks = self.ask(b, self.foods[0])
        save_changes(self.data, {"MY_FOOD_NAMES": "OLIVE"})
        self.send(b, do="rename", picks=picks)
        self.assertEqual(self.names()[0], ("Olive Oil", None))  # not what the page showed any more
        self.assertIn("it would get another name now", self.text(b))
        self.fake.put_does = lambda item: save_changes(self.data, {"MY_FOOD_NAMES": "OIL"})
        puts = self.puts()
        self.rename(b)
        self.assertEqual(self.puts() - puts, 1)
        self.assertIn("was changed in Settings in the meantime", self.text(b))


class BackupTests(FoodNamesTest):
    """food-originals.json in Companion's own backup."""

    def start(self, names=NAMES, **env):
        b = super().start(names, **env)
        self.rename(b)
        self.raw = json.loads(b.get("/backup/file").data)
        return b

    def look(self, b, raw=None):
        b.post("/backup", {"do": "look", "file": (io.BytesIO(json.dumps(raw or self.raw).encode()), "backup.json")}, content_type="multipart/form-data")
        self.page_text = self.text(b, "/backup")
        return self.page_text

    def restore(self, b, *parts):
        seen = re.search(r'name="seen" value="(\w+)"', self.page_text)[1]
        b.post("/backup", {"do": "restore", "seen": seen, "part": list(parts)})
        return self.text(b, "/backup")

    def lose(self):
        for name in (page_.ORIGINALS, page_.FILE):
            (self.data / name).unlink()

    def file(self):
        return read_json(self.data / page_.ORIGINALS)

    def test_in_the_file_and_back_after_both_files_are_gone(self):
        b = self.start()
        kept = self.file()
        self.assertEqual(self.raw["originals"]["names"], kept)
        self.assertNotIn("Original names of foods", self.look(b))  # nothing differs
        self.lose()
        page = self.look(b)
        self.assertIn("7 that Companion does not have here: butter, crème Zorba, Fage Yogurt, GREEK YOGURT, Olive Oil and 2 more", page)
        self.assertNotIn('value="originals-here"', page)
        self.assertRegex(page, r'value="originals"[^>]* checked')
        puts = self.puts()
        self.assertIn("Restored: Original names of foods.", self.restore(b, "originals"))
        self.assertEqual((self.file(), self.puts()), (kept, puts))
        self.assertEqual(len(self.saved()["first"]), 4)  # the second place knows them again too
        self.put_back(b)
        self.assertEqual(self.names(), NAMES)

    def test_only_when_ticked(self):
        b = self.start()
        self.lose()
        self.raw["settings"]["DONE_TAG"] = "Done"
        self.look(b)
        self.restore(b, "settings")
        self.assertEqual(load_saved(self.data).done_tag, "Done")
        self.assertFalse((self.data / page_.ORIGINALS).exists())

    def test_never_over_names_that_are_here_without_asking(self):
        b = self.start()
        self.lose()
        save_changes(self.data, {"FOOD_NAMES": "upper"})
        self.rename(b, self.foods[0], self.foods[6])  # now "olive oil" and the like count as the original names
        here, new = self.file(), self.fake.add_food("Later Food")
        for x in here["foods"].values():
            x["at"] = "2099-01-01T00:00:00Z"
        write_json(self.data / page_.ORIGINALS, here)
        del here["foods"][self.foods[3]["id"]]
        write_json(self.data / page_.ORIGINALS, here)
        page = self.look(b)
        for words in ("1 that Companion does not have here: GREEK YOGURT", "Other names that are here stay.", "3 with another original name here: fage yogurt → Fage Yogurt, olive oil → Olive Oil, weißwurst → Weißwurst", "3 of those here are newer than the backup"):
            self.assertIn(words, page)
        self.assertNotRegex(page, r'value="originals-here"[^>]* checked')
        self.restore(b, "originals")
        self.assertEqual({k: x for k, x in self.file()["foods"].items() if k != self.foods[3]["id"]}, here["foods"])
        self.assertIn("some can be names that Companion gave", self.text(b))
        self.look(b)
        self.restore(b, "originals-here")
        self.assertEqual({k: x["name"] for k, x in self.file()["foods"].items()}, {f["id"]: n for f, (n, _) in zip(self.foods, NAMES)})
        self.assertNotIn("some can be names that Companion gave", self.text(b))
        self.send(b, do="undo", n="1", id=self.foods[6]["id"])  # Undo still knows its own
        self.assertEqual(self.names()[6], ("butter", None))
        self.put_back(b)
        self.assertEqual(self.names(), [*NAMES, (new["name"], None)])

    def test_a_name_that_a_person_gave_since_stays(self):
        b = self.start()
        food = self.foods[0]
        food["name"] = "Good Oil"
        self.rename(b, food)
        self.assertEqual(self.file()["foods"][food["id"]]["name"], "Good Oil")
        self.assertNotIn("Original names of foods", self.look(b))  # the letters are other ones: of no use

    def test_what_was_saved_since_the_question_stays(self):
        b = self.start()
        self.lose()
        plan = backup.plan(self.data, load_saved(self.data), self.raw)
        self.assertEqual(plan.problems, {})
        save_changes(self.data, {"FOOD_NAMES": "upper"})
        self.rename(b, self.foods[0])
        here = self.file()
        backup.restore(self.data, plan, {"originals"})
        self.assertEqual(self.file(), here)

    def test_refused_for_another_mealie_and_when_damaged(self):
        b = self.start()
        self.lose()
        names, mealie = self.raw["originals"]["names"], self.raw["originals"]["mealie"]
        one = next(iter(names["foods"]))
        row = names["foods"][one]
        for part, why in (({"mealie": "another", "names": names}, "belong to another Mealie"), ({"names": names}, "can't tell whether"), ([], "damaged"), ({"mealie": mealie}, "damaged"), ({"mealie": mealie, "names": []}, "damaged"),
                          *(({"mealie": mealie, "names": {**names, "foods": {**names["foods"], one: x}}}, "damaged") for x in (5, {}, {**row, "name": 5}, {**row, "name": " "}, {**row, "at": "long ago"}, {**row, "done": "yes"}, {**row, "plural": 1}))):
            with self.subTest(part=str(part)[:90]):
                page = self.look(b, {**self.raw, "originals": part, "settings": {**self.raw["settings"], "DONE_TAG": "Done"}})
                self.assertIn("This part can't be restored", page)
                self.assertIn(why, page)
                self.assertNotIn('value="originals"', page)
                self.assertIn('value="settings"', page)  # the rest still can
                self.restore(b, "originals")
                self.assertFalse((self.data / page_.ORIGINALS).exists())
        known = read_json(self.data / server.SERVER_FILE)
        write_json(self.data / server.SERVER_FILE, {**known, "other": {"id": "x", "at": ""}})
        self.assertEqual(list(backup.plan(self.data, load_saved(self.data), self.raw).problems), ["originals"])

    def test_an_old_backup_and_a_damaged_file_here(self):
        b = self.start()
        old = {k: v for k, v in self.raw.items() if k != "originals"}
        old["settings"]["DONE_TAG"] = "Done"
        page = self.look(b, old)
        self.assertNotIn("Original names of foods", page)
        self.restore(b, "settings")
        self.assertEqual(load_saved(self.data).done_tag, "Done")
        (self.data / page_.ORIGINALS).write_text("{")
        self.assertIn("The saved original names (food-originals.json in Companion's data folder) can't be read", self.look(b))
        r = b.get("/backup/file")
        self.assertEqual(r.status_code, 200)  # the rest is there, and the page and the file say what is not
        self.b_cancel(b)
        self.assertIn("The original names of foods will not be in it. The saved original names", html.unescape(b.get("/backup").text))
        without = json.loads(r.text)
        self.assertIn("can't be read", backup.left_out(without))
        self.assertEqual(backup.left_out(self.raw), "")
        self.assertEqual(backup.plan(self.data, load_saved(self.data), without).problems, {"originals": ["They are not in this backup: Companion could not read them when it was made."]})
        old["settings"]["DONE_TAG"] = "Other"
        self.look(b, old)
        self.restore(b, "settings")  # settings can still be put back
        self.assertEqual(load_saved(self.data).done_tag, "Other")
        self.assertEqual((self.data / page_.ORIGINALS).read_text(), "{")

    def b_cancel(self, b):
        b.post("/backup", {"do": "cancel"}, page="/backup")

    def test_while_companion_renames_by_itself_the_page_counts_first(self):
        b = self.start([("SMOKED FAGE", None), ("smoked Zorba", None)], FOOD_NAMES="upper")
        self.foods[0]["name"] = "smoked Fage"
        self.lose()
        save_changes(self.data, {"RENAME_FOODS": "true", "FOOD_NAMES": "lower"})
        self.foods[1]["name"] = "smoked zorba"  # its original is "smoked Zorba"
        self.raw["settings"] = {}
        self.assertIn("With everything below switched on Companion renames foods by itself. 1 of the 2 foods", self.look(b))

    def test_thousands_of_foods_fit_and_only_for_an_admin(self):
        b = self.start()
        names = self.raw["originals"]["names"]
        names["foods"].update({f"{n:08d}-0000-4000-8000-000000000000": {"name": f"Food Number {n}", "plural": None, "at": "2026-01-01T00:00:00Z", "done": True} for n in range(5000)})
        web = WebServer(self.page, 0, "127.0.0.1")
        self.addCleanup(web.stop)
        self.assertGreater(len(backup.as_file(self.raw)), 500_000)

        def send(who):
            head = {"Cookie": "; ".join(f"{c.key}={c.value}" for c in who.client._cookies.values()), "Content-Type": "multipart/form-data; boundary=x", "Host": "10.0.0.2:9926"}
            token = re.search(r'name="form_token" value="(\w+)"', who.get("/").text)[1]
            body = "".join(f'--x\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in (("form_token", token), ("do", "look")))
            body += f'--x\r\nContent-Disposition: form-data; name="file"; filename="b.json"\r\n\r\n{backup.as_file(self.raw)}\r\n--x--\r\n'
            c = http.client.HTTPConnection("127.0.0.1", web.port, timeout=20)
            self.addCleanup(c.close)
            try:
                c.request("POST", "/backup", body.encode(), head)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return c.getresponse().status
        self.assertEqual(send(b), 303)
        self.assertIn("5000 that Companion does not have here", self.text(b, "/backup"))
        self.page.people.start_in("look")
        self.assertEqual(send(self.signed_in("robin")), 413)

    def test_the_command(self):
        b = self.start()
        self.lose()
        save_changes(self.data, {"FOOD_NAMES": "upper"})
        self.rename(b, self.foods[6])
        here, path, out = self.file(), self.data / "b.json", io.StringIO()
        write_json(path, self.raw)
        commands.restore_cmd(load_saved(self.data), path, None, True, out)
        self.assertIn("is left out. To put it back too: --only originals-here", out.getvalue())
        self.assertEqual(self.file(), here)
        commands.restore_cmd(load_saved(self.data), path, ["originals-here"], True, out)
        self.assertEqual(self.file()["foods"][self.foods[0]["id"]]["name"], "Olive Oil")


if __name__ == "__main__":
    import unittest
    unittest.main()
