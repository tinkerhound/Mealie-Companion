"""The page Foods that may be the same: who may do what, the question, the backup it needs, and what it says afterwards."""

import copy
import html
import re
import threading
import time
from unittest import mock

from companion import mealie_backup, merge
from companion.config import save_changes
from companion.people import APPROVE, SEE, SETTINGS
from companion.state import stop_writes
from tests.fake_mealie import TOKEN
from tests.test_web import NOW, WebTest

PAGE = "/same-foods"


class MergePageTests(WebTest):
    def start(self, *, backup=True, **env):
        self.connected(**env)
        self.fake.user["admin"] = True
        self.egg, self.eggs = self.fake.add_food("egg"), self.fake.add_food("eggs")
        for name, food in (("Omelet", self.egg), ("Custard", self.egg), ("Cake", self.eggs)):
            self.recipe(name, food)
        if backup:
            self.backup()
        return self.signed_in()

    def recipe(self, name, food):
        live = self.fake.recipes[self.fake.add_recipe(name)["slug"]]
        live["recipeIngredient"] = [{**self.fake.text_line("beaten"), "quantity": 2, "food": copy.deepcopy(food)}]
        return live

    def backup(self):
        out = mealie_backup.backup_now(self.data, self.page._client(self.fake.url, TOKEN), keep=3, now=lambda: NOW)
        self.assertEqual(out.result, mealie_backup.DONE)

    def finish(self):
        for _ in range(1000):
            if not self.page.jobs.busy() and not self.page.backup_jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def send(self, b, data, page=PAGE):
        r = b.post(PAGE, data, page=page)
        self.finish()
        return r

    def look(self, b):
        self.assertEqual(self.send(b, {"do": "look"}).status_code, 303)
        return self.text(b)

    def at(self, gone=None, kept=None):
        return f"{PAGE}?kind=food&from={(gone or self.eggs)['id']}&to={(kept or self.egg)['id']}"

    def form(self, page):
        found = re.search(r'name="seen" value="(\w+)"', page)
        return {"do": "merge", "kind": "food", "from": self.eggs["id"], "to": self.egg["id"], "seen": found[1] if found else "x"}

    def asked(self):
        return self.fake.count("PUT", "/api/")

    def test_from_the_look_to_the_history(self):
        b = self.start()
        self.assertIn(f'href="{PAGE}"', b.get("/whats-missing").text)
        self.fake.requests.clear()
        self.assertIn("Nobody looked yet", self.text(b))
        self.assertFalse([r for r in self.fake.requests if r["path"].startswith(("/api/recipes", "/api/foods"))])
        page = self.look(b)
        self.assertIn("1 group of names", page)
        self.assertIn("One is the plural of the other.", page)
        self.assertRegex(page, r'egg</span> <span class="sm">in 2 recipes</span> <span class="pill">Would stay')
        self.assertIn("Merge “eggs” into “egg”…", page)
        self.assertNotIn("merge all", page.lower())
        ask = self.text(b, self.at())
        for words in ("Merge “eggs” into “egg”?", "Can't be undone", "1 recipe will change", ">Cake</a>", "gets this name as an alias", "Keep “eggs” instead", "Yes, merge for good", "shopping lists, cookbooks and meal plan rules"):
            self.assertIn(words, ask)
        self.assertIn("2 recipes will change", self.text(b, self.at(self.egg, self.eggs)))
        self.assertEqual(self.asked(), 0)
        self.assertEqual(self.send(b, self.form(ask)).status_code, 303)
        page = self.text(b)
        self.assertIn("“eggs” is merged into “egg”. 1 recipe changed", page)
        self.assertIn("No names look the same", page)
        self.assertEqual(self.fake.merges, [("food", "eggs", "egg")])
        history = self.text(b, "/history")
        self.assertIn("Merged the food “eggs” into “egg”", history)
        self.assertIn("by Alex", history)
        self.assertIn("This can't be undone", history)
        self.assertNotIn('value="undo"', history)
        self.assertNotIn(">Undo<", history)
        self.assertIn("Merged the food", self.text(b, "/"))
        self.send(b, self.form(ask))  # the same form again, with Back
        self.assertIn("Nothing was merged", self.text(b))
        self.assertEqual(len(self.fake.merges), 1)

    def test_dry_run(self):
        b = self.start()
        self.look(b)
        form = self.form(self.text(b, self.at()))
        save_changes(self.data, {"DRY_RUN": "true"})
        self.assertIn("Merging is only possible with the dry run off", self.text(b))
        ask = self.text(b, self.at())
        self.assertIn("the dry run is on", ask)
        self.assertNotIn("Yes, merge for good", ask)
        self.send(b, form)
        self.assertIn("the dry run is on", self.text(b))
        self.assertEqual(self.asked(), 0)

    def test_stopped(self):
        b = self.start()
        self.look(b)
        form = self.form(self.text(b, self.at()))
        stop_writes(self.data, "a test", NOW)
        self.assertNotIn("Yes, merge for good", self.text(b, self.at()))
        self.send(b, form)
        self.assertIn("has stopped changing recipes (a test)", self.text(b))
        self.assertEqual(self.asked(), 0)

    def test_who_may(self):
        admin = self.start()
        self.look(admin)
        form = self.form(self.text(admin, self.at()))
        robin = next(p["user"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.signed_in("robin")
        for can, status in ((SEE, 403), (APPROVE, 403), (SETTINGS, 200)):
            data = self.page.people.load()
            data["people"][robin["id"]]["own"] = {can: True}
            from companion.store import write_json
            write_json(self.page.people.path, data)
            b = self.browser()
            b.sign_in("robin")
            self.assertEqual(b.get(PAGE).status_code, status, can)
        ask = self.text(b, self.at())
        self.assertIn("Only a household admin can merge", ask)
        self.assertNotIn("Yes, merge for good", ask)
        for data in (form, {"do": "settle"}, {"do": "looked"}, {"do": "start-over"}, {**form, "backup": "now"}):
            self.assertEqual(self.send(b, data).status_code, 403)
        self.assertEqual(self.asked(), 0)
        self.assertEqual(self.send(b, {**form, "do": "hide"}).status_code, 303)  # nothing changes in Mealie
        self.assertIn("Not the same: 1 pair", self.text(b))

    def test_without_a_token_or_signed_out(self):
        b = self.start()
        self.look(b)
        form = self.form(self.text(b, self.at()))
        self.assertEqual(b.raw_post(PAGE, form).status_code, 400)
        out = self.browser()
        self.assertEqual(out.get(PAGE).headers["Location"], "/sign-in")
        self.assertEqual(self.asked(), 0)

    def test_no_access_key_gets_here(self):
        self.start()
        _, key = self.page.make_key("All", (SEE, SETTINGS, APPROVE), False)
        r = self.browser().get(PAGE, Authorization=f"Bearer {key}")
        self.assertNotEqual(r.status_code, 200)
        self.assertNotIn("same-foods", " ".join(str(r) for r in self.app.url_map.iter_rules() if str(r).startswith("/api")))

    def test_the_backup_first(self):
        b = self.start(backup=False, MEALIE_BACKUP_CHECK="false")
        self.look(b)
        ask = self.text(b, self.at())
        self.assertIn("First a backup of Mealie", ask)
        self.assertNotIn("Yes, merge for good", ask)
        self.send(b, self.form(ask))
        self.assertIn("Nothing was merged", self.text(b))
        r = self.send(b, {"kind": "food", "from": self.eggs["id"], "to": self.egg["id"], "backup": "now"}, page=self.at())
        self.assertIn(self.eggs["id"], r.headers["Location"])
        self.assertEqual(self.asked(), 0)  # a backup never starts what comes after it
        self.assertIn("Yes, merge for good", self.text(b, r.headers["Location"]))
        self.assertEqual(mealie_backup.load(self.data)["made"][0]["check"]["result"], "fine")

    def test_not_the_same_and_back(self):
        b = self.start()
        self.look(b)
        self.send(b, {"do": "hide", "kind": "food", "from": self.eggs["id"], "to": self.egg["id"]})
        page = self.text(b)
        self.assertIn("not shown together any more", page)
        self.assertNotIn("Merge “eggs”", page)
        self.assertNotIn("Yes, merge", self.text(b, self.at()))
        self.assertNotIn("Merge “eggs”", self.look(b))
        self.send(b, {"do": "show", "from": self.eggs["id"], "to": self.egg["id"]})
        self.assertIn("Merge “eggs”", self.text(b))

    def test_the_list_of_hidden_pairs_is_damaged(self):
        b = self.start()
        self.look(b)
        form, path = self.form(self.text(b, self.at())), self.data / merge.HIDDEN_FILE
        self.send(b, {**form, "do": "hide"})
        path.write_text("{")
        page = self.text(b)
        self.assertIn("Your list of pairs that are not the same is damaged", page)
        self.assertNotIn("Merge “eggs”", page)
        self.assertNotIn("No names look the same", page)
        self.assertNotIn("Yes, merge", self.text(b, self.at()))
        self.assertIn("not-the-same.json", self.text(b, self.at()))
        for data in (form, {**form, "do": "hide"}):
            self.send(b, data)
            self.assertIn("Nothing was merged or changed", self.text(b))
        self.assertEqual((self.asked(), path.read_text()), (0, "{"))
        self.send(b, {"do": "start-over"})
        page = self.text(b)
        self.assertIn("The list starts empty", page)
        self.assertNotIn("is damaged", page)
        self.assertIn("Merge “eggs” into “egg”…", page)
        self.assertIn("could not be read, so it started empty again", self.text(b, "/history"))

    def test_it_stops_after_the_other_names_were_added(self):
        b = self.start()
        self.look(b)
        self.fake.put_does = lambda item: self.fake.recipes["cake"].update(updatedAt=self.fake.now())
        self.send(b, self.form(self.text(b, self.at())))
        for path in (PAGE, "/history"):
            page = self.text(b, path)
            self.assertIn("edited in Mealie at the same moment", page)
            self.assertIn("“egg” has these other names now: eggs.", page)
        self.assertEqual(self.fake.merges, [])

    def test_names_are_only_text(self):
        b = self.start()
        for name in ('<script>alert("1")</script>', '<SCRIPT>ALERT("1")</SCRIPT>'):
            self.recipe(name, self.fake.add_food(name))
        self.send(b, {"do": "look"})
        a, c = self.fake.foods[-2:]
        for path in (PAGE, self.at(a, c)):
            raw = b.get(path).text
            self.assertNotIn('<script>alert', raw)
            self.assertIn("&lt;script&gt;alert", raw)

    def test_double_click_and_two_people(self):
        b, other = self.start(), self.signed_in()
        self.look(b)
        form, hold = self.form(self.text(b, self.at())), threading.Event()
        real = merge._read_all
        with mock.patch.object(merge, "_read_all", lambda *a: (hold.wait(10), real(*a))[1]):
            token = re.search(r'name="form_token" value="(\w+)"', b.get(PAGE).text)[1]
            for _ in range(2):
                b.raw_post(PAGE, {**form, "form_token": token})
            other.post(PAGE, form)
            self.assertIn("Merging, and comparing every recipe", self.text(other))
            self.assertIn("still busy", self.text(b) + self.text(other) + html.unescape(b.get(PAGE).text))
            hold.set()
            self.finish()
        self.assertEqual(self.fake.merges, [("food", "eggs", "egg")])

    def test_a_problem_and_i_looked(self):
        b = self.start()
        self.look(b)

        def does(first, second):
            self.fake.really_merge(first, second)
            self.fake.recipes["cake"]["recipeIngredient"][0]["quantity"] = 5
        self.fake.merge_does = does
        self.send(b, self.form(self.text(b, self.at())))
        page = self.text(b)
        self.assertIn("did not go as it should", page)
        self.assertIn("Cake: ingredient 1: quantity differs.", page)
        self.assertIn("Please look: merging “eggs” into “egg”", page)
        self.assertIn("Cake: ingredient 1: quantity differs.", self.text(b, "/history"))
        self.send(b, {"do": "looked"})
        self.assertNotIn("Please look: merging", self.text(b))

    def test_no_clear_answer(self):
        b = self.start()
        self.look(b)
        self.fake.fail_next("PUT", "/api/foods/merge", 504)
        with mock.patch.object(merge, "wait"):
            self.send(b, self.form(self.text(b, self.at())))
        self.assertIn("Not clear yet: merging “eggs” into “egg”", self.text(b))
        self.fake.really_merge(self.eggs, self.egg)
        self.send(b, {"do": "settle"})
        page = self.text(b)
        self.assertIn("“eggs” is merged into “egg”", page)
        self.assertNotIn("Not clear yet", page)

    def test_show_more(self):
        b = self.start()
        for a in "abcde":
            for c in "bcdfghk":
                self.fake.add_food(f"q{a}{c}o"), self.fake.add_food(f"Q{a}{c}o")
        page = self.look(b)
        self.assertIn("36 groups", page)
        more = re.search(r'href="([^"]*show=\d+)">Show more \((\d+) left', page)
        self.assertEqual(page.count("Not the same</button>") + int(more[2]), 36)
        self.assertGreater(self.text(b, more[1]).count("Not the same</button>"), page.count("Not the same</button>"))

    def test_a_strange_address(self):
        b = self.start()
        self.look(b)
        for path in (f"{PAGE}?from=x", f"{PAGE}?kind=food&from=&to=", f"{PAGE}?kind=zz&from={self.eggs['id']}&to={self.egg['id']}", self.at(self.egg, self.egg), f"{PAGE}?show=zz"):
            self.assertNotIn("Yes, merge", self.text(b, path))
        self.assertEqual(b.post(PAGE, {"do": "nonsense"}).status_code, 303)
        (self.data / merge.LOOK_FILE).write_text("{")
        self.assertIn("Nobody looked yet", self.text(b))


del WebTest  # its own tests run in test_web
