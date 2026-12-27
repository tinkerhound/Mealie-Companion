"""The small lines above the steps of an easy copy (easy_notes.py)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from companion import easy, easy_notes, easy_sync
from companion.ai import AiClient
from companion.easy_sync import SyncStore
from companion.store import SnapshotStore
from companion.timing import Times
from tests.test_easy import EasyTest, answer, recipe

CAKE = ["Mix the flour and butter.", "Bake at 350°F for 45 minutes."]
KNOWN = Times(20, 65, 65, False)


def setUpModule():
    """The rules for "You can sit down" are kept and tested, although nobody is shown that line now (easy_notes.OFFER_SIT)."""
    patch = mock.patch.object(easy_notes, "OFFER_SIT", True)
    patch.start()
    unittest.addModuleCleanup(patch.stop)



def made(steps, **more):
    """What the lines of a copy with these steps were made for."""
    return easy_notes.made_for([{"note": "x"}], recipe(steps, **more), recipe(steps))


SIT = (
    "Bake for 45 minutes, until golden brown.",
    "Bake at 350°F (175°C) for 25 to 30 minutes, until golden and puffed.",
    "Chill the dough for 1 hour 30 minutes.",
    "Let the dough rise for 1 hour, until doubled.",
    "Rest the meat for 10 minutes.",
    "Let the cake cool in the pan for 15 minutes.",
    "Roast the potatoes 40 minutes.",
    "Marinate the chicken in the fridge for at least 2 hours.",
    "Pour into pan and bake 25-30 minutes, until golden.",
    "Refrigerate for 30 minutes.",
    "Leave to stand for 20 minutes.",
    "Bake about 1 hour.",
    "Cover and let rise in a warm place for 45 minutes.",
)
STOP = (
    "Refrigerate overnight.",
    "The dough can be made a day ahead.",
    "Cover and chill for 4 hours or overnight.",
    "This can be prepared up to 2 days in advance.",
    "Soak the beans overnight.",
    "Chill for 24 hours.",
    "Marinate the beef in the fridge for at least 4 hours.",
)
NOTHING = (
    "Bake for 9 minutes.",
    "Bake for 45 minutes, turning once.",
    "Bake for 45 minutes, basting every 15 minutes.",
    "Simmer for 2 hours.",
    "Fry for 10 minutes.",
    "Stir for 10 minutes.",
    "Bake until golden.",
    "Bake for 30 minutes and chop the parsley.",
    "Let stand up to 2 hours.",
    "Do not let it sit for 20 minutes.",
    "Bake 20 minutes covered and 15 minutes uncovered.",
    "Chill, stirring occasionally, for 30 minutes.",
    "At the same time: bake the bread for 30 minutes.",
    "Bake for 40 minutes, rotating the pan halfway.",
    "Bake 30 minutes, then remove the foil and bake 10 minutes more.",
    "Chill for 30 minutes if the dough is soft.",
    "Heat the oven 30 minutes before baking.",
    "Mix the dough. Bake for 40 minutes.",
    "Bake for 40 minutes, watching closely.",
    "This cannot be made ahead.",
    "Cook in the slow cooker overnight.",
    "Drain the soaked beans.",
    "Leftovers keep overnight in the fridge.",
    "Refrigerate overnight, turning the meat twice.",
    "Do not refrigerate overnight.",
    "Store in the fridge for 3 days.",
    "Add the rest of the milk and wait 10 minutes.",
    "Serve the next day.",
    "Bake, brushing with glaze, for 20 minutes.",
    "Leave the pan on low heat for 20 minutes.",
    "Bake with 1 tsp baking soda.",
    "Let the oil cool while you chop for 10 minutes.",
    "Let the hot oil sit for 15 minutes.",
    "Bake 25 minutes in batches.",
    "Let sit for 15 minutes, skimming the foam.",
    "Refrigerate overnight then bake for 30 minutes.",
)


class WholeRecipeTest(unittest.TestCase):
    def line(self, steps, times=KNOWN, total=None):
        return easy_notes.whole_recipe(recipe(steps, totalTime=total), times)

    def test_the_total_and_the_hands_on_time(self):
        self.assertEqual(self.line(CAKE), "Whole recipe: about 1 hour 5 minutes, hands-on about 20 minutes")
        self.assertEqual(self.line(CAKE, total="1 hour 32 minutes"), "Whole recipe: about 1 hour 30 minutes, hands-on about 20 minutes")
        self.assertEqual(self.line(CAKE, None, "about 1 hour and 30 min"), "Whole recipe: about 1 hour 30 minutes")

    def test_what_goes_on_at_the_same_time_counts_once(self):
        def total(*steps, known):
            return self.line(list(steps), Times(0, known, known, False)).removeprefix("Whole recipe: about ").split(", hands-on")[0]
        rest, roast = "Let the dough rest for 30 minutes.", "Roast the chicken for 45 minutes."
        self.assertEqual(total(rest, "Simmer the filling for 20 minutes while the dough rests.", "Bake for 20 minutes.", known=30), "50 minutes")
        self.assertEqual(total(roast, "Cook the rice for 20 minutes while the chicken roasts.", "Simmer the gravy for 10 minutes.", known=45), "55 minutes")
        self.assertEqual(total("Bake for 30 minutes.", "Cook the sauce for 20 minutes in the meantime.", known=30), "30 minutes")
        self.assertEqual(total("Bake for 30 minutes.", "Make the sauce meanwhile, simmering 20 minutes.", known=30), "30 minutes")
        self.assertEqual(total("Bake for 30 minutes.", "Cook the sauce for 40 minutes in the meantime.", "Rest 10 minutes.", known=40), "50 minutes")
        self.assertEqual(total(roast, "Rest it for 10 minutes.", "Cook the rice for 20 minutes while the chicken rests.", known=45), "1 hour 5 minutes")
        self.assertEqual(total(rest, "Knead for 5 minutes while the oven heats.", known=30), "35 minutes")  # nothing with a time goes on
        self.assertEqual(total(rest, "Bake for 20 minutes, and meanwhile make the sauce.", known=30), "50 minutes")
        for steps in ((roast, "Rest it for 10 minutes.", "Cook the rice for 20 minutes while the chicken roasts."), (roast, "Cook the rice for 20 minutes while it cools."),
                      ("Let rise for 1 hour.", "While preheating the oven for 30 minutes, shape the loaf.", "Bake 40 minutes."),
                      (rest, "Bake the base and meanwhile simmer the sauce for 20 minutes.")):  # during which?
            self.assertEqual(total(*steps, known=60), "", steps)

    def test_never_less_than_the_times_in_the_steps(self):
        def total(*steps, known=1, hands_on=0):
            return self.line(list(steps), Times(hands_on, known, known, False)).removeprefix("Whole recipe: about ").split(", hands-on")[0]
        soup = ["Saute the onion for 5 minutes, stir in the cumin and cook 1 minute.", "Add the lentils, bring to a boil, then simmer for 20 to 25 minutes."]
        self.assertEqual(total(*soup, known=26, hands_on=5), "35 minutes")
        self.assertEqual(total("Mix.", known=31), "35 minutes")  # up, not down
        self.assertEqual(total("Mix.", known=30), "30 minutes")
        self.assertEqual(total("Bake for 30 to 40 minutes. Fry for 10 minutes.", known=40), "50 minutes")
        self.assertEqual(total("Fry the fish for 4 to 5 minutes per side.", "Rest for 10 minutes.", known=14), "20 minutes")
        self.assertEqual(total("Simmer for 30 minutes to 1 hour.", known=60), "1 hour")
        self.assertEqual(total("Simmer for 30 minutes. Meanwhile, fry the onions for 10 minutes.", known=30), "30 minutes")
        self.assertEqual(total("Simmer for 10 minutes. Meanwhile, roast the squash for 40 minutes.", known=40), "40 minutes")
        self.assertEqual(total("Bake for 40 minutes, stirring every 10 minutes.", known=40), "40 minutes")
        self.assertEqual(total("Fry the fish for 5 minutes each side.", known=10), "10 minutes")
        self.assertEqual(total("Cook a pound of beef for 10 minutes.", known=10), "10 minutes")
        self.assertEqual(total("Bake the base for 30 minutes.", "Cook the glaze for 20 minutes while stirring often.", known=45), "50 minutes")
        self.assertEqual(total("Roast for 1 hour, basting for the last 10 minutes.", "Rest for 20 minutes.", known=60), "1 hour 20 minutes")
        self.assertEqual(total("Simmer 30 minutes.", "Keep stirring and cook 25 minutes.", known=40), "55 minutes")
        self.assertEqual(total("Bake for 25 minutes.", "Keep covered and bake for 25 minutes more.", known=30), "50 minutes")
        self.assertEqual(total("Chill for 40 minutes.", "Bake for 30 minutes while you make the sauce.", known=45), "1 hour 10 minutes")
        self.assertEqual(total("Simmer for 30 minutes.", "Meanwhile, fry the onions for 10 minutes, then boil the rice for 25 minutes.", known=30), "")  # a row of its own?
        self.assertEqual(total("Simmer for 10 minutes. After 5 minutes, add the peas.", known=10), "10 minutes")
        self.assertEqual(total("Cook for 10 minutes. It keeps for 5 hours.", known=10), "10 minutes")
        for unsure in ("Simmer the sauce for 20 minutes while the rice cooks for 15 minutes.", "While the cake cools for 20 minutes, whip the cream.", "Mix. After 1 hour in the fridge, fry for 5 minutes."):
            self.assertEqual(total("Bake for 40 minutes.", unsure, known=70), "", unsure)
        for unsure in ("Fry in batches, 5 minutes each.", "Simmer for up to 40 minutes.", "Roast for 20 minutes per pound.", "Roast 20 minutes a pound.", "For each pound, roast for 20 minutes.",
                       "Roast for 45 minutes per kg."):
            self.assertEqual(total(unsure, known=50), "", unsure)
        self.assertEqual(self.line(["Simmer for 20 to 25 minutes."], None, "31 minutes"), "Whole recipe: about 30 minutes")  # the recipe's own stays

    def test_nothing_rather_than_a_guess(self):
        self.assertEqual(self.line(CAKE, None), "")
        for wait in ("Let the dough rise until doubled.", "Refrigerate overnight.", "Bake until golden.", "Cook in the slow cooker."):
            self.assertEqual(self.line([*CAKE, wait]), "", wait)
        self.assertEqual(self.line(CAKE, Times(20, 700, 60, True)), "")
        for total in ("30 minutes", "1 day 2 hours", "1 hour plus chilling", "90", "PT1H30M"):
            self.assertEqual(self.line(CAKE, None, total), "", total)
        self.assertEqual(self.line([*CAKE, "Chill overnight."], KNOWN, "2 hours"), "")  # can't be true
        for total in ("1 to 2 hours", "45-60 minutes", "1 hour or 2 hours"):
            self.assertEqual(self.line(CAKE, None, total), "", total)
        for longer in ("Ferment for 3 days.", "Bake for one and a half hours.", "Chill for 2 hours."):
            self.assertEqual(self.line([*CAKE, longer], KNOWN), "", longer)
            self.assertEqual(self.line([*CAKE, longer], None, "1 hour"), "", longer)
        self.assertTrue(self.line([*CAKE, "It keeps for 3 days."]))

    def test_a_long_wait_without_a_number(self):
        for wait in ("Marinate for a couple of hours.", "Refrigerate for several hours.", "Freeze for a few hours.", "Leave in the fridge until tomorrow.", "Smoke it all day."):
            self.assertEqual(self.line([wait], None, "1 hour"), "", wait)
        for wait in ("Stew until the meat is tender.", "Ferment until bubbly.", "Infuse until fragrant.", "Smoke until done.", "Brine until firm.", "Cook on low until the meat falls apart."):
            self.assertEqual(self.line([wait], Times(15, 30, 30, False)), "", wait)
        self.assertTrue(self.line(["Cook the onions until soft.", CAKE[1]]))
        self.assertTrue(self.line(["Chill for half an hour.", "Bake for eight hours."], None, "9 hours"))

    def test_the_short_ways_to_write_a_total(self):
        for total, words in (("1h 30m", "1 hour 30 minutes"), ("1h 20m", "1 hour 20 minutes"), ("45m", "45 minutes"), ("2h", "2 hours")):
            self.assertEqual(self.line(["Mix."], None, total), f"Whole recipe: about {words}", total)
        for total in ("1 hour, 1 hour", "30 minutes 1 hour", "0m", "m", "1h 30m plus chilling"):
            self.assertEqual(self.line(["Mix."], None, total), "", total)

    def test_only_a_whole_line_is_ours(self):
        for line in ("Whole recipe: about 1 hour 5 minutes, hands-on about 20 minutes", "You can sit down for about 45 minutes", "You can stop here and go on later",
                     "Whole recipe: about 10 hours · You can stop here and go on later"):
            self.assertEqual("".join(easy_notes.ours(line)), line.replace(easy_notes.BETWEEN, ""), line)
        self.assertEqual(easy_notes.ours(""), ("", ""))
        for line in ("Whole recipe: about 2 hours in my kitchen", "You can sit down for about 45 minutes (no)", "You can stop here and go on later!", "Whole recipe: about 2 hours · Cake",
                     "You can sit down for about a while", "Cake time", "You can stop here and go on later · Whole recipe: about 2 hours"):
            self.assertIsNone(easy_notes.ours(line), line)

    def test_the_work_in_the_steps_counts_and_is_never_more_than_the_total(self):
        self.assertIn("hands-on about 30 minutes", self.line(["Knead the dough for 30 minutes.", CAKE[1]], Times(10, 80, 80, False)))
        self.assertEqual(self.line(CAKE, Times(90, 90, 90, False), "1 hour"), "Whole recipe: about 1 hour")

    def test_the_line_follows_the_first_step(self):
        old = recipe(CAKE)["recipeInstructions"]
        old[0]["summary"] = "Whole recipe: about 1 hour"
        new = [recipe(["Take out: a bowl."])["recipeInstructions"][0], *[dict(s) for s in old]]
        easy_notes.follow(old, new, [None, 0, 1], [0, 1, 2], recipe(CAKE), made(CAKE))
        self.assertEqual([s["summary"] for s in new], ["Whole recipe: about 1 hour", "", ""])
        new = [dict(s) for s in old]
        new[1]["text"] = "Bake at 350°F for 50 minutes."
        easy_notes.follow(old, new, [0, 1], [1, 2], recipe([CAKE[0], new[1]["text"]]), made(CAKE))
        self.assertEqual([s["summary"] for s in new], ["", ""])


class BreakTest(unittest.TestCase):
    def line(self, text, source=None, later=(), after=None):
        items = [{"text": text, "from": 1, "kind": "action"}] + ([{"text": after, "from": 2, "kind": "action"}] if after else [])
        return easy_notes.break_at(items, 0, [source or text, *later])

    def test_only_a_wait_with_a_time_or_the_recipes_own_words(self):
        for text in SIT:
            self.assertTrue(self.line(text).startswith("You can sit down for about "), text)
        for text in STOP:
            self.assertEqual(self.line(text), "You can stop here and go on later", text)
        for text in NOTHING:
            self.assertEqual(self.line(text), "", text)
        self.assertEqual(self.line("Roast the pork for 5 hours."), "You can sit down for about 5 hours")  # the oven is on
        self.assertEqual(self.line("Bake for 25 to 30 minutes, until golden brown."), "You can sit down for about 25 minutes")

    def test_nothing_when_something_happens_meanwhile(self):
        bake = "Bake for 45 minutes."
        self.assertTrue(self.line(bake, "Stir the milk in. Bake for 45 minutes. Let it cool.", ["Serve while warm."]))
        self.assertEqual(self.line(bake, "Bake for 45 minutes. Baste every 10 minutes."), "")
        self.assertEqual(self.line(bake, "Bake for 50 minutes."), "")  # not what the recipe says
        self.assertEqual(self.line(bake, after="At the same time: chop the parsley."), "")
        for later in (["Meanwhile, make the icing."], ["Mix.", "While the cake bakes, make the icing."], ["Mix.", "10 minutes before it is done, add the cheese."]):
            self.assertEqual(self.line(bake, later=later), "", later)

    def test_not_on_the_lines_of_the_code(self):
        for item in ({"text": "Bake for 45 minutes.", "from": 0, "kind": "prepare"}, {"text": "Bake for 45 minutes.", "from": 1, "kind": "oven"}):
            self.assertEqual(easy_notes.break_at([item], 0, ["Bake for 45 minutes."]), "")

    def test_two_lines_above_the_first_step_and_what_syncing_does_with_them(self):
        r = recipe(["Soak the beans overnight.", "Bake for 45 minutes.", "Chill for 30 minutes."], totalTime="10 hours")
        items = [{"text": s["text"], "from": n, "kind": "action"} for n, s in enumerate(r["recipeInstructions"], 1)]
        easy_notes.add(items, r, ("times", "breaks"), None)
        both = "Whole recipe: about 10 hours · You can stop here and go on later"
        self.assertEqual([i["note"] for i in items], [both, "You can sit down for about 45 minutes", "You can sit down for about 30 minutes"])
        old = [{"text": i["text"], "summary": i["note"]} for i in items]
        old[2]["summary"] = ""  # a person took it off
        now = recipe([old[0]["text"], "Bake for 55 minutes.", old[2]["text"]], totalTime="10 hours")
        new = [{**o, "text": s["text"]} for o, s in zip(old, now["recipeInstructions"])]
        easy_notes.follow(old, new, [0, 1, 2], [1, 2, 3], now, easy_notes.made_for(items, r, r))
        self.assertEqual([s["summary"] for s in new], ["You can stop here and go on later", "You can sit down for about 55 minutes", ""])
        now = recipe([old[0]["text"], "Bake for 45 minutes, turning once.", old[2]["text"]], totalTime="10 hours")
        new = [{**old[0]}, {**old[1], "text": now["recipeInstructions"][1]["text"]}, {**old[2], "summary": "Mine"}]
        easy_notes.follow(old, new, [0, 1, 2], [1, 2, 3], now, easy_notes.made_for(items, r, r))
        self.assertEqual([s["summary"] for s in new], [both, "", "Mine"])


class CopyTest(EasyTest):
    """A recipe with a version waiting, made with EASY_TIMES or EASY_BREAKS."""

    def version(self, notes=("times",), total="1 hour 30 minutes"):
        comp = self.easy_only(easy_for="chosen", easy_sync="ask")
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter", "2 cups flour"], steps=CAKE)
        self.fake.recipes[r["slug"]]["totalTime"] = total
        self.ai.replies.append(answer({1: ["Mix the flour and butter."], 2: ["Bake at 350°F for 45 minutes."]}))
        return comp, easy.suggest(AiClient(self.ai.url, "fake-model"), self.store, comp.client.get_recipe(r["id"]), notes=notes, now=self.clock)

    def test_the_copy_gets_what_the_card_showed_and_the_original_nothing(self):
        comp, saved = self.version()
        line = "Whole recipe: about 1 hour 30 minutes"
        self.assertEqual(easy.card(saved)["new"][0]["summary"], line)
        self.assertIn(f"  ({line})", easy.describe(saved))
        original = comp.client.get_recipe(saved["recipeId"])
        self.apply(comp, original)
        steps = self.the_copy()["recipeInstructions"]
        self.assertEqual([s["summary"] for s in steps], [line] + [""] * (len(steps) - 1))
        self.assertEqual([s["text"] for s in steps], [i["text"] for i in saved["items"]])
        self.assertEqual(comp.client.get_recipe(saved["recipeId"]), original)

    def test_off_and_dry_run(self):
        comp, saved = self.version(notes=())
        self.assertFalse(any("note" in i for i in saved["items"]))
        self.assertEqual(comp.config.easy_notes, ("check",))  # the only one that is on by itself
        comp, saved = self.version()
        before = len(self.fake.recipes)
        self.apply(comp, comp.client.get_recipe(saved["recipeId"]), dry_run=True)
        self.assertEqual(len(self.fake.recipes), before)

    def test_syncing_does_not_see_the_line(self):
        comp, saved = self.version()
        rid = saved["recipeId"]
        self.apply(comp, comp.client.get_recipe(rid))
        live, queue = self.the_copy(), SyncStore(self.data)

        def look():
            return easy_sync.look(self.store, queue, comp.client.get_recipe(rid), comp.client.get_recipe(live["id"]), ai=None, style="standard",
                                  now=self.clock)
        self.assertEqual(list(look()), [])
        for words in ("Whole recipe: about 9 hours", ""):  # a person changes it, or takes it off
            live["recipeInstructions"][0]["summary"] = words
            live["updatedAt"] = f"2099-01-01T00:00:0{len(words) % 9}+00:00"
            self.assertEqual(list(look()), [])

    def test_a_time_that_changes_takes_the_line_off(self):
        comp, saved = self.version()
        rid, queue = saved["recipeId"], SyncStore(self.data)
        self.apply(comp, comp.client.get_recipe(rid))
        original = next(r for r in self.fake.recipes.values() if r["id"] == rid)
        original["recipeInstructions"][1]["text"] = "Bake at 350°F for 55 minutes."
        original["updatedAt"] = "2099-01-01T00:00:00+00:00"
        [item] = easy_sync.look(self.store, queue, comp.client.get_recipe(rid), comp.client.get_recipe(self.the_copy()["id"]), ai=None,
                                style="standard", now=self.clock)
        easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, queue, item["key"], now=self.clock)
        steps = self.the_copy()["recipeInstructions"]
        self.assertIn("55 minutes", " ".join(s["text"] for s in steps))
        self.assertEqual({s["summary"] for s in steps}, {""})


    def test_a_break_follows_a_synced_time(self):
        comp, saved = self.version(notes=("breaks",))
        rid, queue = saved["recipeId"], SyncStore(self.data)
        self.apply(comp, comp.client.get_recipe(rid))
        self.assertEqual(self.the_copy()["recipeInstructions"][-1]["summary"], "You can sit down for about 45 minutes")
        original = next(r for r in self.fake.recipes.values() if r["id"] == rid)
        original["recipeInstructions"][1]["text"] = "Bake at 350°F for 55 minutes."
        original["updatedAt"] = "2099-01-01T00:00:00+00:00"
        [item] = easy_sync.look(self.store, queue, comp.client.get_recipe(rid), comp.client.get_recipe(self.the_copy()["id"]), ai=None,
                                style="standard", now=self.clock)
        self.assertEqual(easy_sync.card(item)["ways"][0]["new"]["steps"][-1]["summary"], "You can sit down for about 55 minutes")
        easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, queue, item["key"], now=self.clock)
        self.assertEqual(self.the_copy()["recipeInstructions"][-1]["summary"], "You can sit down for about 55 minutes")
        self.assertEqual(self.the_copy()["recipeInstructions"][-1]["text"], "Bake at 350°F for 55 minutes.")

    def test_a_new_recipe_gets_the_hands_on_time_from_its_tags(self):
        comp = self.companion(cleanup=False, easy=True, easy_for="new", easy_times=True, ai_tags=True)
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter", "2 cups flour"], steps=CAKE)
        time = {"handsOnMinutes": 20, "totalMinutes": 65, "eveningMinutes": 65, "overnight": False}
        self.ai.replies += [json.dumps({"time": time, "categories": [], "tags": [], "newNames": []}),
                            answer({1: ["Mix the flour and butter."], 2: ["Bake at 350°F for 45 minutes."]})]
        comp.cycle()
        self.assertEqual(self.store.get(r["id"])["items"][0]["note"], "Whole recipe: about 1 hour 5 minutes, hands-on about 20 minutes")


class RememberTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def test_kept_while_only_companion_changes_the_words(self):
        r = recipe(CAKE)
        easy_notes.remember(self.data, r, KNOWN)
        self.assertEqual(easy_notes.known_times(self.data, r), KNOWN)
        other = recipe(["Mix the butter and the flour.", CAKE[1]])
        self.assertIsNone(easy_notes.known_times(self.data, other))  # a person changed the steps
        easy.follow_own_write(self.data, r, other)
        self.assertEqual(easy_notes.known_times(self.data, other), KNOWN)
        longer = recipe([CAKE[0], "Bake at 350°F for 90 minutes."])
        easy.follow_own_write(self.data, other, longer)
        self.assertIsNone(easy_notes.known_times(self.data, longer))

    def test_a_damaged_file_is_nothing_known(self):
        (self.data / "recipe-times").mkdir()
        easy_notes.remember(self.data, recipe(CAKE), KNOWN)
        path = self.data / "recipe-times" / f"{recipe(CAKE)['id']}.json"
        good = path.read_text()
        for text in ("{", '{"times": {"total": "x"}}', "[]", *(good.replace("65", x) for x in ("NaN", "Infinity", "-65", "1e300", "true"))):
            path.write_text(text)
            self.assertIsNone(easy_notes.known_times(self.data, recipe(CAKE)), text)

    def test_a_folder_that_cannot_be_written_stops_nothing_else(self):
        r, other = recipe(CAKE), recipe(["Mix the butter and the flour.", CAKE[1]])
        easy_notes.remember(self.data, r, KNOWN)
        (self.data / "easy-suggestions").mkdir()
        with mock.patch.object(easy_notes, "write_json", side_effect=PermissionError("no")), mock.patch.object(easy.EasyStore, "note_write") as noted:
            easy.follow_own_write(self.data, r, other)
        noted.assert_called_once()


for name in [n for n in dir(EasyTest) if n.startswith("test")]:
    setattr(CopyTest, name, None)  # they run in test_easy.py
del EasyTest

if __name__ == "__main__":
    unittest.main()
