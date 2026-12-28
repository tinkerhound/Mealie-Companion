"""A choice that a step gives ("milk, cream or yogurt") stays in clearer steps, or a person hears about it."""

import copy
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion import choices
from companion.cleanup_feature import TASKS, CleanupRefused, NoChange, SuggestionStore, _checked, apply_suggestion, chosen_steps, follow_recipe, make_suggestion, nothing_to_check
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.writer import undo
from tests.fake_mealie import TOKEN, FakeMealie

LOST = [
    ("Melt the chocolate/candy melt/almond bark.","Melt the chocolate or almond bark.",["candy melt"]),
    ("Melt the chocolate/candy melt/almond bark.","Melt the candy melt or almond bark.",["chocolate"]),
    ("Melt the chocolate/candy melt/almond bark.","Melt the chocolate or candy melt.",["almond bark"]),
    ("Add the milk, cream or yogurt.","Add the milk or cream.",["yogurt"]),
    ("Add the milk, cream or yogurt.","Add the milk or yogurt.",["cream"]),
    ("Add the milk, cream, or yogurt.","Add the cream or yogurt.",["milk"]),
    ("Bake in a loaf pan or muffin tin.","Bake in a loaf pan.",["muffin tin"]),
    ("Bake in a loaf pan or muffin tin.","Bake in a muffin tin.",["loaf pan"]),
    ("Stir with a spoon or spatula.","Stir with a tool.",["spoon","spatula"]),
    ("Add the red or white wine.","Add the red wine.",["white wine"]),
    ("Add the red or white wine.","Add the white wine.",["red"]),
    ("Use a loaf pan or cake pan.","Use a loaf pan.",["cake pan"]),
    ("Add chopped walnuts or pecans.","Add the chopped pecans.",["chopped walnuts"]),
    ("Use fresh or frozen berries.","Use fresh berries.",["frozen berries"]),
    ("Use fresh or frozen berries.","Use the berries, fresh.",["frozen berries"]),
    ("Bake or fry the fish.","Bake the fish.",["fry"]),
    ("Cook in the oven or on the stovetop.","Cook in the oven.",["stovetop"]),
    ("Brush with butter (or margarine).","Brush with butter.",["margarine"]),
    ("Add butter, or use margarine.","Add butter.",["margarine"]),
    ("Use either butter and/or oil.","Use butter.",["oil"]),
    ("Add 2 or 3 cups milk or cream.","Add 2 or 3 cups milk.",["cream"]),
    ("Top with chives, parsley, or both.","Top with chives.",["parsley"]),
    ("Add 1 cup milk or 1 cup cream.","Add 1 cup milk.",["cream"]),
    ("Use the loaf, cake or muffin pan.","Use the loaf or cake pan.",["muffin pan"]),
    ("Pour the melted chocolate or candy coating over.","Pour the melted chocolate over.",["candy coating"]),
    ("Top with whipped cream or a scoop of ice cream.", "Top with whipped cream.", ["ice cream"]),
    ("Serve warm or at room temperature.","Serve warm.",["room temperature"]),
]
NOT_LOST = [
    ("Add the milk, cream or yogurt.","Add your yogurt/cream/milk.",[]),
    ("Bake in a loaf pan or muffin tin.","Bake in a muffin pan or in a loaf pan.",[]),
    ("Use the loaf pan or cake pan.","Use a loaf or cake pan.",[]),
    ("Use red or white wine.","Use red wine or white wine.",[]),
    ("Add milk or heavy cream.","Add milk or cream.",[]),
    ("Add the berries or cookies.","Add berry pieces or a cookie.",[]),
    ("Cut the loaves or cakes.","Cut the cake or loaf.",[]),
    ("Bake 2 or 3 minutes or until golden.","Bake 2-3 minutes, until golden.",[]),
    ("Bake at 350F/175C for an hour or so.","Bake at 350F.",[]),
    ("Wait a minute or two.","Wait briefly.",[]),
    ("Season with salt, or to taste.","Season with salt.",[]),
    ("Do not stir or shake the pan.","Leave the pan.",[]),
    ("Cook until brown or golden.","Cook until done.",[]),
    ("Add more or less water, or else it burns.","Add water.",[]),
    ("Stir, whether or not it is thick, w/ a spoon.","Stir with a spoon.",[]),
    ("See www.a.com/milk/cream or https://b.org/x/y for more.","See more.",[]),
    ("Cook in the air fryer or oven.","Use the oven or airfryer.",[]),
    ("Use one or two eggs.","Use eggs.",[]),
    ("Add 1/2 cup water.","Add water.",[]),
    ("Put it in the refrigerator or freezer.","Put in the fridge or freeze it.",[]),
    ("Roer de melk/room erdoor.","Stir in the milk or cream.",[]),
    ("Chill an hour or overnight.","Chill an hour.",[]),
    ("Repeat with the remaining dough or save it for later.", "Repeat with the remaining dough, or keep it for later.", []),
    ("Take it out when the cheese is melted or bubbly.", "Take it out when the cheese melts or bubbles.", []),
    ("Simmer for longer or shorter.","Simmer.",[]),
]

# "|" between steps. Each new step is made of the old one in its place, or all of the only one.
KEPT_PAIRS = [
    ("Fry in butter or oil.|Grease the pan with oil.", "Fry in oil or butter.|Grease the pan with the oil."),
    ("Add the ham or bacon.|Fry the onion.", "Get out the ham or bacon.|Fry the onion with it."),
    ("Whisk the eggs.|Pour in the stock or wine.", "Whisk the eggs, then pour in the stock.|Or use the wine."),
    ("Once the oil shimmers, add the leek or onion.", "Add the onion or leek once the oil shimmers."),
    ("If you don't have a rack, use foil or a plate.", "No rack? Use a plate or foil."),
    ("Add 3 eggs or ½ cup applesauce.", "Add ½ cup applesauce or 3 eggs."),
    ("Use 1 1/2 cups milk or 1 1/4 cups cream.", "Pour in 1 1/2 cups of milk or 1 1/4 cups of cream."),
    ("Roast in the oven or cook on the grill.", "Cook on the grill, or roast in the oven."),
    ("Grill the corn or boil it.", "Boil or grill the corn."),
    ("Spread with butter or, for less fat, quark.", "Spread with quark (less fat) or butter."),
    ("Top with feta, or you can use goat cheese.", "Top with feta or goat cheese."),
    ("Bake in the oven. Or use a pizza stone on the grill.", "Bake in the oven, or on a pizza stone on the grill."),
    ("Add the peas or corn, and the rice.", "Add the rice and the peas or corn."),
    ("Season with thyme or sage and rosemary.", "Season with rosemary and either sage or thyme."),
    ("Do not add the salt, soy sauce or lemon yet.", "Wait with the salt, soy sauce and lemon."),
    ("Turn the slices or shake the basket halfway.", "Halfway, shake the basket or turn the slices."),
    ("Serve right away or keep it warm in the oven.", "Serve at once, or keep warm in the oven."),
    ("Use a whisk or fork to beat the eggs and milk.", "Beat the eggs and milk with a fork or whisk."),
    ("Taste, and add more vinegar or sugar if you like.", "Taste it. If you like, add more sugar or vinegar."),
    ("Add water if it looks dry or cracks.", "If it is dry or cracked, add water."),
    ("Add the beans and simmer, or transfer to a slow cooker.", "Add the beans. Simmer, or move everything to a slow cooker."),
    ("Cook until the onions soften or start to brown.", "Cook until the onions are soft or starting to brown."),
]
LOST_PAIRS = [
    ("Knead by hand for 10 minutes or use a mixer for 5.", "Knead by hand for 10 minutes."),
    ("Brush with egg or milk.|Warm the milk.", "Brush with egg.|Warm the milk."),
    ("Use a wok or skillet.|Wipe the skillet clean.", "Use a wok.|Wipe the skillet clean."),
    ("Mash the beans.|Stir in lime or lemon.|Serve with lemon.", "Mash the beans.|Stir in lime.|Serve with lemon."),
    ("When the water boils, add the penne or fusilli.", "When the water boils, add the penne."),
    ("If you don't have a rack, use foil or a plate.", "If you don't have a rack, use foil."),
    ("Without a mixer, use a whisk or fork.", "Without a mixer, use a whisk."),
    ("Add 3 eggs or ½ cup applesauce.", "Add 3 eggs."),
    ("Use 1 cup milk or 1 1/4 cups cream.", "Use 1 cup milk."),
    ("Add 2 eggs or 1.5 cups pumpkin.", "Add 2 eggs."),
    ("Roast in the oven or cook on the grill.", "Roast in the oven."),
    ("Grill the corn, or boil it.", "Grill the corn."),
    ("Fry the tofu or bake it until crisp.", "Fry the tofu until crisp."),
    ("Spread with butter or, for less fat, quark.", "Spread with butter."),
    ("Top with feta, or you can use goat cheese.", "Top with feta."),
    ("Bake in the oven. Or use a pizza stone on the grill.", "Bake in the oven."),
    ("Simmer in stock. Or in water.", "Simmer in stock."),
]
NOW_BOTH = [
    ("Add the peas or corn.", "Add the peas and corn."),
    ("Top with cream, yogurt or fruit.", "Top with cream, yogurt and fruit."),
    ("Season with thyme or sage.", "Season with thyme & sage."),
    ("Fold in nuts/raisins.", "Fold in the nuts and raisins."),
]


def pair(old, new):
    old, new = old.split("|"), new.split("|")
    return old, new, [[n] for n in range(1, len(new) + 1)] if len(old) == len(new) else [[1]] * len(new)


class ReadTests(unittest.TestCase):
    def test_pairs(self):
        for old, new in KEPT_PAIRS:
            self.assertEqual((choices.lost(*pair(old, new)), choices.joined(*pair(old, new))), ({}, {}), (old, new))
        for old, new in LOST_PAIRS:
            self.assertTrue(choices.lost(*pair(old, new)), (old, new))
        for old, new in NOW_BOTH:
            self.assertEqual(choices.lost(*pair(old, new)), {}, (old, new))
            self.assertTrue(choices.joined(*pair(old, new)), (old, new))

    def test_both_when_the_recipe_says_both(self):
        for old, new in (("Add milk or cream. Whisk the milk and cream.", "Add milk or cream. Whisk the milk and cream."), ("Add milk or cream.", "Milk and cream both work here."),
                         ("Get milk or cream and pour it in.", "Get the milk and cream. Pour in the milk or cream."), ("Add milk or cream.", "Add milk or cream, and stir.")):
            self.assertEqual(choices.joined([old], [new]), {}, new)

    def test_another_way_to_write_accents(self):
        old = "Add crème fraîche or jalapeño."
        self.assertEqual(choices.lost([old], [unicodedata.normalize("NFD", old)]), {})
        self.assertEqual(choices.lost([unicodedata.normalize("NFD", old)], [old]), {})

    def test_a_choice_that_is_gone(self):
        for old, new, gone in LOST:
            self.assertEqual(choices.lost([old], [new]), {0: gone}, (old, new))

    def test_no_alarm(self):
        for old, new, _ in NOT_LOST:
            self.assertEqual(choices.lost([old], [new]), {}, (old, new))
        for old, *_ in LOST + NOT_LOST:
            self.assertEqual(choices.lost([old], [old]), {}, old)

    def test_each_place_in_a_list(self):
        for start, end, *names in (("Melt the ", ".", "chocolate", "candy melt", "almond bark"), ("Add the ", " and stir.", "milk", "cream", "yogurt"),
                                   ("Bake in a ", " for 20 minutes.", "loaf pan", "muffin tin")):
            for write in ("/".join, lambda x: " or ".join(x), lambda x: ", ".join(x[:-1]) + " or " + x[-1], lambda x: ", ".join(x[:-1]) + ", or " + x[-1]):
                old = start + write(names) + end
                for name in names:
                    left = [n for n in names if n != name]
                    self.assertEqual(choices.lost([old], [start + " or ".join(left) + end]), {0: [name]}, (old, name))
                self.assertEqual(choices.lost([old], [start + ", ".join(names[::-1]) + end]), {})

    def test_it_may_go_to_another_step(self):
        self.assertEqual(choices.lost(["Add milk or cream.", "Stir."], ["Add milk.", "Stir. Cream works too."]), {})
        self.assertEqual(choices.lost(["Stir.", "Add milk or cream."], ["Stir.", "Add milk."]), {1: ["cream"]})

    def test_long_text(self):
        for part in ("milk or ", "milk, ", "milk/", ") or ", "or ", "a or b, ", "and /", "milk", "in the , ", "not milk or , ", ".aa/", "milk or cream. ", "bake it or fry it. ", "or, a ", "for a or, "):
            text, start = part * (40_000 // len(part)), time.perf_counter()
            for new in ("b", text.replace(" or ", " and ")):
                choices.lost([text], [new]), choices.joined([text], [new])
            self.assertLess(time.perf_counter() - start, 5, part)


STEPS = ["mix the flour with milk, cream or yogurt", "put it in a loaf pan or muffin tin", "bake 12 minutes at 350°F", "let cool"]


def answer(*steps):
    return {"steps": [{"text": t, "from": list(f), "uses": []} for t, *f in steps], "additions": []}


ONE = answer(("Mix the flour with milk or cream.", 1), ("Put it in a loaf pan or muffin tin.", 2), ("Bake for 12 minutes at 350°F.", 3), ("Let it cool.", 4))


class SuggestionTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = MealieClient(self.fake.url, TOKEN)
        self.store, self.suggestions = SnapshotStore(Path(tmp.name)), SuggestionStore(Path(tmp.name))
        self.slug = self.fake.add_recipe("Bread", ["2 cups flour"], steps=STEPS)["slug"]

    def recipe(self):
        return self.client.get_recipe(self.slug)

    def save(self, reply, put_back=True, level="normal"):
        r = self.recipe()
        self.suggestions.save(_checked(r, copy.deepcopy(reply), "m", level, "2026-01-01T00:00:00+00:00",
                                       [i["referenceId"] for i in r["recipeIngredient"]], put_back=put_back).data)
        return self.suggestions.get(r["id"])

    def texts(self, saved):
        return [s["text"] for s in saved["newSteps"]]

    def test_the_ai_is_told(self):
        for level, task in TASKS.items():
            self.assertIn('"milk, cream or yogurt" keeps all three', task, level)

    def test_the_old_words_come_back_and_the_rest_stays(self):
        for level in TASKS:
            saved = self.save(ONE, level=level)
            self.assertEqual(self.texts(saved), [STEPS[0], *(s["text"] for s in ONE["steps"][1:])])
            self.assertEqual(saved["kept"], ["Step 1 under “Now” keeps the old words: the AI had left out “yogurt”, and that is one of the choices."])
            self.assertEqual((saved["warnings"], nothing_to_check(saved)), ([], False))

    def test_asking_the_ai_does_the_same(self):
        ai = SimpleNamespace(ask=lambda *a, **kw: SimpleNamespace(data=copy.deepcopy(ONE), model="m"))
        self.assertEqual(self.texts(make_suggestion(ai, self.recipe()).data)[0], STEPS[0])

    def test_shown_is_written_and_undo_works(self):
        before = [s["text"] for s in self.recipe()["recipeInstructions"]]
        saved = self.save(ONE)
        apply_suggestion(self.client, self.store, self.suggestions, self.recipe(), dry_run=True)
        self.assertEqual(self.fake.count("PATCH"), 0)
        apply_suggestion(self.client, self.store, self.suggestions, self.recipe())
        self.assertEqual([s["text"] for s in self.recipe()["recipeInstructions"]], self.texts(saved))
        undo(self.client, self.store, self.slug)
        self.assertEqual([s["text"] for s in self.recipe()["recipeInstructions"]], before)

    def test_joined_steps_come_back_together(self):
        saved = self.save(answer(("Mix the flour with milk, cream or yogurt. Put it in a loaf pan.", 1, 2), *((s["text"], *s["from"]) for s in ONE["steps"][2:])))
        self.assertEqual(self.texts(saved), [*STEPS[:2], "Bake for 12 minutes at 350°F.", "Let it cool."])
        self.assertIn("Steps 1 and 2 under “Now” keep the old words: the AI had left out “muffin tin”", saved["kept"][0])

    def test_two_steps_that_each_lost_one(self):
        saved = self.save(answer(("Mix the flour with cream or yogurt.", 1), ("Put it in a muffin tin.", 2), *((s["text"], *s["from"]) for s in ONE["steps"][2:])))
        self.assertEqual((self.texts(saved)[:2], len(saved["kept"]), saved["warnings"]), (STEPS[:2], 2, []))

    def test_a_warning_when_nothing_else_would_be_left(self):
        saved = self.save(answer(("Combine the flour with milk or cream.", 1), *((t, n) for n, t in enumerate(STEPS[1:], 2))))
        self.assertEqual((saved["warnings"], saved["kept"]), (["step 1 under “Now” gives a choice that is gone: “yogurt”"], []))
        self.assertFalse(nothing_to_check(saved))
        with self.assertRaises(NoChange):
            self.save(answer(*((t, n) for n, t in enumerate(STEPS, 1))))

    def test_no_suggestion_when_all_it_does_is_lose_a_choice(self):
        with self.assertRaisesRegex(NoChange, "loses a choice"):
            self.save(answer((ONE["steps"][0]["text"], 1), *((t, n) for n, t in enumerate(STEPS[1:], 2))))

    def test_and_in_place_of_or(self):
        both = copy.deepcopy(ONE)
        both["steps"][0]["text"] = "Mix the flour with milk, cream and yogurt."
        saved = self.save(both)
        self.assertEqual(self.texts(saved)[0], STEPS[0])
        self.assertEqual(saved["kept"], ["Step 1 under “Now” keeps the old words: the AI had made it “cream and yogurt”, and that is a choice between them, not both."])
        saved = self.save(both, put_back=False)
        self.assertEqual(saved["warnings"], ["step 1 under “Now” gives a choice, and now it says both: “cream and yogurt”"])
        self.assertFalse(nothing_to_check(saved))

    def test_a_saved_suggestion_only_gets_the_warning(self):
        old = self.save(ONE, put_back=False)
        self.suggestions.save({**old, "warnings": []})  # made before there was a check
        self.fake.recipes[self.slug]["updatedAt"] = "2030-01-01T00:00:00+00:00"
        now = follow_recipe(self.suggestions, self.recipe())
        self.assertEqual((self.texts(now), now["kept"], len(now["warnings"])), (self.texts(old), [], 1))

    def test_a_choice_that_moved_goes_along_when_one_change_is_switched_off(self):
        moved = answer(("Mix the flour with milk or cream.", 1), ("Or add the yogurt, then put it in a loaf pan or muffin tin.", 2),
                       *((s["text"], *s["from"]) for s in ONE["steps"][2:]))
        saved = self.save(moved)
        self.assertEqual((saved["warnings"], saved["kept"]), ([], []))
        off = [str(n) for n, change in enumerate(saved["changes"]) if all(p["old"] != [2] for p in change)]
        with self.assertRaisesRegex(CleanupRefused, "a choice would be gone: “yogurt”"):
            chosen_steps(saved, self.recipe(), off)
        warned = self.save(ONE, put_back=False)
        self.assertEqual(len(chosen_steps(warned, self.recipe(), ["0", "1"])), 4)  # the page said that it is gone


if __name__ == "__main__":
    unittest.main()
