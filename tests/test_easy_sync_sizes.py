"""Easy to follow sync: an amount given in two sizes, "2 pounds (905 g)", goes over as a whole or not at all."""

import unittest
from unittest import mock

from companion import easy_sync, measure_feature
from companion.cleanup_feature import CleanupRefused
from companion.measures import What, add_other
from tests.test_easy import answer
from tests.test_easy_sync import frozen
from tests.test_easy_sync_safety import SafetyTest

# before, after: as one of the two says it, and what the other one then has to say
WHOLE = (
    ("2 pounds (905 g)", "3 pounds (1.4 kg)"), ("1 cup (240 ml)", "2 cups (480 ml)"),
    ("9x13-inch (23x33 cm)", "8x8-inch (20x20 cm)"), ("500 g (1.1 lb)", "750 g (1.7 lb)"),
    ("1 cup (240 ml)", "2 cups"), ("1 cup (240 ml)", "1 cup (250 ml)"),
    ("9-inch (23 cm)", "8-inch (20 cm)"), ("23 cm (9 inch)", "20 cm (8 inch)"), ("20x20 cm (8x8 inches)", "23x33 cm (9x13 inches)"),
    ("½ cup (120 ml)", "¾ cup (180 ml)"), ("1 1/2 cups (360 ml)", "2 1/2 cups (600 ml)"),
    ("1½ cups (360 ml)", "2½ cups (600 ml)"), ("2-3 pounds (0.9-1.4 kg)", "3-4 pounds (1.4-1.8 kg)"),
    ("1 to 2 cups (240 to 480 ml)", "2 to 3 cups (480 to 720 ml)"), ("8 fl oz (240 ml)", "16 fl oz (475 ml)"),
    ("8 oz. (225 g)", "12 oz. (340 g)"), ("1 quart (945 ml)", "2 quarts (1.9 l)"), ("1 cup (8 oz / 225 g)", "2 cups (16 oz / 450 g)"),
    ("1 cup plus 2 tablespoons (150 g)", "2 cups plus 2 tablespoons (290 g)"), ("1 kg (1,000 g)", "2 kg (2,000 g)"),
    ("2 lb/900 g", "3 lb/1.4 kg"), ("2 lb / 900 g", "3 lb / 1.4 kg"), ("2 pounds [905 g]", "3 pounds [1.4 kg]"),
    ("2 pounds (about 905 g)", "3 pounds (about 1.4 kg)"), ("1 (14 oz) can", "1 (28 oz) can"),
    ("2 cans (14 oz each)", "3 cans (14 oz each)"),
    ("350°F (175°C)", "400°F (200°C)"), ("175°C (350°F)", "200°C (400°F)"), ("350°F/175°C", "400°F/200°C"),
    ("350°F (about 175°C)", "400°F (about 200°C)"), ("350°F (175°C)", "400°F"), ("350°F (177°C)", "350°F (175°C)"),
    ("350-375°F (175-190°C)", "400-425°F (205-220°C)"),
    ("1 hour (60 minutes)", "2 hours (120 minutes)"), ("90 minutes (1 1/2 hours)", "60 minutes (1 hour)"),
    ("20-25 minutes", "30-35 minutes"), ("2 cups", "3 cups"),
    ("200°C (180°C fan)", "220°C (200°C fan)"), ("425°F (220°C/gas mark 7)", "350°F (175°C/gas mark 4)"),
    ("2 pounds or 905 g", "3 pounds or 1.4 kg"), ("8 oz., 225 g,", "12 oz., 340 g,"), ("3 onions/450 g", "4 onions/600 g"),
    ("1 cup / 2 sticks", "2 cups / 4 sticks"), ("1 hour and 15 minutes (75 minutes)", "1 hour and 30 minutes (90 minutes)"),
    ("1-1/2 cups (360 ml)", "2-1/2 cups (600 ml)"), ("1 kilo (2.2 lb)", "2 kilos (4.4 lb)"))

# an amount before and after: each gets its bracket from the measurements feature, "2 lb (32 oz / 905 g)"
AMOUNTS = (("2 lb", "3 lb"), ("32 oz", "48 oz"), ("1.4 kg", "2 kg"), ("1500 g", "2000 g"), ("1 quart", "2 quarts"),
           ("4 cups", "8 cups"), ("2-3 lb", "3-4 lb"), ("1.5 l", "2 l"), ("½ lb", "1½ lb"), ("16 fl oz", "24 fl oz"),
           ("1 pint", "2 pints"), ("2 lb", "20 oz"), ("2 lb", "1 kg"))
THREE = What(smaller=True, bigger=True)  # "2 lb (32 oz / 905 g)"
OWN = What(smaller=True, bigger=True, other=False)  # "2 lb (32 oz)"


def recipe(steps, lines=()):
    return {"recipeInstructions": [{"text": t, "title": ""} for t in steps],
            "recipeIngredient": [{"referenceId": f"r{n}", **(x if isinstance(x, dict) else {"note": x})}
                                 for n, x in enumerate(lines)]}


def parsed(quantity, unit, food, note=""):
    return {"quantity": quantity, "unit": {"name": unit} if unit else None, "food": {"name": food}, "note": note}


class PlanTest(unittest.TestCase):
    """The plans as they are made, without Mealie. ``way`` "to-original": the copy was edited."""

    def plan(self, way, source, edited, target, *, target_now=None):
        """All are recipes; returns (what is said to have changed, the plan)."""
        was = {easy_sync.SOURCE[way]: source, easy_sync.TARGET[way]: target}
        now = {easy_sync.SOURCE[way]: edited, easy_sync.TARGET[way]: target_now or target}
        origin = [{"from": n, "kind": "action"} for n in range(1, len(source["recipeInstructions"]) + 1)]
        base = easy_sync.first_baseline(was["original"], was["copy"], origin)
        base["refs"] = {i["referenceId"]: i["referenceId"] for i in source["recipeIngredient"]}
        both = easy_sync.carried(base, easy_sync.snap(now["original"]), easy_sync.snap(now["copy"]))
        side = easy_sync.SOURCE[way]
        said = easy_sync.differences(base[side], both[side])
        if way == easy_sync.TO_ORIGINAL:
            return said, easy_sync.plan_to_original(base, both, now["original"], now["copy"])

        def as_it_is(ai, original, numbers, style):  # in the place of the AI: the step as the original says it
            steps = original["recipeInstructions"]
            return ({n: [{"text": steps[n - 1]["text"], "from": n, "kind": "action", "title": ""}] for n in numbers},
                    [], "")

        with mock.patch.object(easy_sync, "_new_items", as_it_is):
            try:
                return said, easy_sync.plan_to_copy(None, base, both, now["original"], now["copy"], "short")
            except CleanupRefused as exc:
                return said, {"manual": str(exc)}

    def step(self, way, before, after, other=None, text="Use {} for the dish."):
        """(what is said, the other one's new step or None, the plan)"""
        source, edited, target = (recipe([text.format(x)]) for x in (before, after, before if other is None else other))
        said, plan = self.plan(way, source, edited, target)
        steps = (plan.get("changes") or {}).get("recipeInstructions")
        return said, steps[0]["text"] if steps else None, plan

    def test_both_sizes_of_a_step_go_to_the_original(self):
        for before, after in WHOLE:
            with self.subTest(before=before, after=after):
                said, text, plan = self.step("to-original", before, after)
                self.assertEqual(said, [f"Step 1: {before.strip(',')} -> {after.strip(',')}".replace(") can", ")")])
                self.assertEqual(text, f"Use {after} for the dish.", plan)

    def test_both_sizes_of_a_step_go_to_the_copy(self):
        for before, after in WHOLE:
            with self.subTest(before=before, after=after):
                said, text, plan = self.step("to-copy", before, after)
                self.assertEqual(said, [f"Step 1: {before.strip(',')} -> {after.strip(',')}".replace(") can", ")")])
                self.assertEqual(text, f"Use {after} for the dish.", plan)

    def test_the_words_between_an_amount_and_its_second_size(self):
        for before, after in (("2 pounds ground beef (905 g)", "3 pounds ground beef (1.4 kg)"),
                              ("2 cups flour (250 g)", "3 cups flour (375 g)"),
                              ("2 onions (300 g)", "3 onions (450 g)"),
                              ("2 pounds (905 g, trimmed)", "3 pounds (1.4 kg, trimmed)")):
            _, text, plan = self.step("to-original", before, after)
            self.assertEqual(text, f"Use {after} for the dish.", plan)
        # the other one puts the words elsewhere and says "about"
        _, text, plan = self.step("to-original", "2 pounds (905 g) beef", "3 pounds (1.4 kg) beef",
                                  "2 pounds of beef (about 905 g)")
        self.assertEqual(text, "Use 3 pounds of beef (about 1.4 kg) for the dish.", plan)

    def test_only_one_of_the_two_has_a_second_size(self):
        for before, after, other, wanted in (
                ("2 pounds (905 g)", "3 pounds (1.4 kg)", "2 pounds", "3 pounds"),
                ("2 pounds", "3 pounds", "2 pounds (905 g)", "3 pounds"),
                ("9x13-inch", "8x8-inch", "9x13-inch (23x33 cm)", "8x8-inch"),
                ("350°F", "400°F", "350°F (175°C)", "400°F"), ("350°F", "400°F", "350°F (about 175°C)", "400°F"),
                ("350°F", "400°F", "350°F/175°C", "400°F"), ("2 lb", "3 lb", "2 lb/900 g", "3 lb"),
                ("350°F (175°C)", "400°F (200°C)", "350°F", "400°F"),
                ("2 cans", "3 cans", "2 cans (14 oz)", "3 cans (14 oz)")):
            with self.subTest(before=before, after=after, other=other):
                _, text, plan = self.step("to-original", before, after, other)
                self.assertEqual(text, f"Use {wanted} for the dish.", plan)
        # a second size that is taken away is said, so auto asks
        self.assertIn("905 g", self.step("to-original", "2 pounds", "3 pounds", "2 pounds (905 g)")[2]["unsure"])
        # only the second size is another: nothing to do for one that does not say it
        self.assertTrue(self.step("to-original", "1 cup (240 ml)", "1 cup (250 ml)", "1 cup")[2].get("nothing"))

    def test_a_second_size_added_or_taken_away_is_wording(self):
        for one in ("2 pounds", "9x13-inch", "350°F", "1 1/2 cups", "2-3 pounds"):
            both = add_other(one)
            self.assertNotEqual(one, both)
            for before, after in ((one, both), (both, one)):
                self.assertEqual(self.step("to-original", before, after)[0], [], (before, after))

    def test_two_sizes_that_do_not_match_are_by_hand(self):
        cases = (("2 pounds (905 g)", "3 pounds (905 g)"), ("2 pounds (905 g)", "2 pounds (1.4 kg)"),
                 ("1 cup (120 g)", "2 cups (120 g)"), ("1 cup (120 g)", "1 cup (240 g)"),
                 ("9x13-inch (23x33 cm)", "8x8-inch (23x33 cm)"), ("350°F (175°C)", "400°F (175°C)"),
                 ("350°F/175°C", "400°F/175°C"), ("2 lb/900 g", "3 lb/900 g"), ("1 hour (60 minutes)", "2 hours (60 minutes)"),
                 ("2 pounds beef (905 g)", "3 pounds beef (905 g)"), ("½ cup (120 ml)", "¾ cup (120 ml)"),
                 ("2-3 pounds (0.9-1.4 kg)", "3-4 pounds (0.9-1.4 kg)"), ("2 onions (300 g)", "3 onions (300 g)"),
                 ("1 cup (8 oz / 225 g)", "2 cups (16 oz / 225 g)"), ("2 pounds or 905 g", "3 pounds or 905 g"),
                 ("9x13-inch (23x33 cm)", "9x13-inch (23x23 cm)"), ("9-inch (23 cm)", "9-inch (25 cm)"),
                 ("2 pounds (905 g, trimmed)", "2 pounds (1.4 kg, trimmed)"), ("4 cups 500 g", "6 cups 500 g"),
                 ("3 hours, 180 minutes,", "2 hours, 180 minutes,"), ("200°C (180°C fan)", "220°C (180°C fan)"))
        for way in ("to-original", "to-copy"):
            for before, after in cases:
                for other in (before, before.split(" (")[0].split("/")[0].split(" or ")[0]):
                    with self.subTest(way=way, before=before, after=after, other=other):
                        _, text, plan = self.step(way, before, after, other)
                        self.assertIsNone(text)
                        self.assertIn("do not match", plan["manual"])

    def test_an_old_mistake_does_not_stop_another_change(self):
        """What did not match before the edit is not this edit's fault."""
        for way in ("to-original", "to-copy"):
            text = "Add 1 pound (900 g) beef and bake {} minutes."
            _, plan = self.plan(way, recipe([text.format(30)]), recipe([text.format(40)]), recipe([text.format(30)]))
            self.assertEqual(plan["changes"]["recipeInstructions"][0]["text"], text.format(40))

    def test_a_mistake_in_two_sizes_can_be_put_right(self):
        """An edit that makes the two sizes match is no mismatch, though only one of the two was changed."""
        cases = (("4 pounds (1.4 kg)", "3 pounds (1.4 kg)"), ("3 pounds (905 g)", "3 pounds (1.4 kg)"),
                 ("10x10-inch (20x20 cm)", "8x8-inch (20x20 cm)"), ("400°F (175°C)", "350°F (175°C)"),
                 ("2 cups (240 ml)", "2 cups (480 ml)"), ("3 lb/900 g", "2 lb/900 g"))
        for way in ("to-original", "to-copy"):
            for before, after in cases:
                with self.subTest(way=way, before=before, after=after):
                    _, text, plan = self.step(way, before, after)
                    self.assertEqual(text, f"Use {after} for the dish.", plan)
        for before, after in (("4 pounds (1.4 kg)", "5 pounds (1.4 kg)"), ("4 pounds (1.4 kg)", "2 pounds (1.4 kg)"),
                              ("4 pounds (1.4 kg)", "3.5 pounds (1.4 kg)")):  # still wrong
            self.assertIn("do not match", self.step("to-original", before, after)[2]["manual"], after)

    def test_brackets_about_something_else(self):
        for before, after in (("1 cup stock (reserve 1/2 cup for later)", "2 cups stock (reserve 1/2 cup for later)"),
                              ("9-inch round pan (or one 9x13-inch pan)", "8-inch round pan (or one 9x13-inch pan)"),
                              ("2 pounds beef and the onions (300 g)", "3 pounds beef and the onions (300 g)")):
            _, text, plan = self.step("to-original", before, after)
            self.assertEqual(text, f"Use {after} for the dish.", plan)

    def test_pictures_and_markup_stay(self):
        source, edited = recipe(["Mix 2 pounds (905 g) beef."]), recipe(["Mix 3 pounds (1.4 kg) beef."])
        _, plan = self.plan("to-original", source, edited, recipe(["Mix <b>2 pounds</b> (905 g) beef ![x](a12.jpg)"]))
        self.assertEqual(plan["changes"]["recipeInstructions"][0]["text"], "Mix <b>3 pounds</b> (1.4 kg) beef ![x](a12.jpg)")

    def test_brackets_that_are_no_size_stay(self):
        for words in ("(about 5 minutes)", "(optional)", "(see step 3)", "(the big one)"):
            _, text, plan = self.step("to-original", f"2 cups {words}", f"3 cups {words}")
            self.assertEqual(text, f"Use 3 cups {words} for the dish.", plan)
        said, text, _ = self.step("to-original", "2 cups milk, stir (about 5 minutes)", "2 cups milk, stir (about 7 minutes)")
        self.assertEqual((said, text), (["Step 1: 5 minutes -> 7 minutes"],
                                        "Use 2 cups milk, stir (about 7 minutes) for the dish."))

    def test_a_size_that_is_only_in_brackets(self):
        said, text, _ = self.step("to-original", "the big pan (9x13-inch)", "the big pan (8x8-inch)")
        self.assertEqual((said, text), (["Step 1: 9x13-inch -> 8x8-inch"], "Use the big pan (8x8-inch) for the dish."))

    def test_several_second_sizes_in_one_step(self):
        text = "Mix {} flour with {} milk, pour into a {} pan and bake at {} for {}."
        old = ("2 cups (240 g)", "1 cup (240 ml)", "9-inch (23 cm)", "350°F (175°C)", "1 hour (60 minutes)")
        new = ("3 cups (360 g)", "2 cups (480 ml)", "8-inch (20 cm)", "400°F (200°C)", "2 hours (120 minutes)")
        for way in ("to-original", "to-copy"):
            for k in range(len(old)):
                after = [new[n] if n == k else x for n, x in enumerate(old)]
                if k == 0 or k == 1:  # "2 cups" and "1 cup" would change places: a person decides
                    after[1 - k] = new[1 - k]
                    after[0] = "4 cups (480 g)"
                    after[1] = "3 cups (720 ml)"
                source, edited = recipe([text.format(*old)]), recipe([text.format(*after)])
                _, plan = self.plan(way, source, edited, source)
                self.assertEqual(plan["changes"]["recipeInstructions"][0]["text"], text.format(*after))

    def test_the_preheat_line_of_the_copy_gets_no_stale_celsius(self):
        for there in ("350°F (175°C)", "350°F (about 175°C)", "350°F/175°C", "350°F"):
            original, now = recipe(["Bake at 350°F."]), recipe(["Bake at 400°F."])
            base = easy_sync.first_baseline(original, recipe([f"Preheat the oven to {there}.", "Bake at 350°F."]),
                                            [{"from": 1, "kind": "preheat"}, {"from": 1, "kind": "action"}])
            copied = recipe([f"Preheat the oven to {there}.", "Bake at 350°F."])
            both = easy_sync.carried(base, easy_sync.snap(now), easy_sync.snap(copied))
            made = ({1: [{"text": "Bake at 400°F.", "from": 1, "kind": "action", "title": ""}]}, [], "")
            with mock.patch.object(easy_sync, "_new_items", return_value=made):
                plan = easy_sync.plan_to_copy(None, base, both, now, copied, "short")
            self.assertEqual([s["text"] for s in plan["changes"]["recipeInstructions"]],
                             ["Preheat the oven to 400°F.", "Bake at 400°F."], there)

    # --- ingredient lines ---------------------------------------------------------------------------

    def line(self, way, before, after, other=None):
        source, edited, target = (recipe(["Mix."], [x]) for x in (before, after, before if other is None else other))
        said, plan = self.plan(way, source, edited, target)
        lines = (plan.get("changes") or {}).get("recipeIngredient")
        return said, lines[0] if lines else None, plan

    def test_both_sizes_of_an_ingredient_go_over(self):
        for way in ("to-original", "to-copy"):
            for before, after in WHOLE:
                if any(x in before for x in ("°", "minutes", "inch", "each")) or "cm" in before:
                    continue
                with self.subTest(way=way, before=before, after=after):
                    said, line, plan = self.line(way, f"{before} milk", f"{after} milk")
                    self.assertTrue(said)
                    self.assertEqual(line["note"], f"{after} milk", plan)
            said, line, _ = self.line(way, parsed(2, "pound", "beef", "(905 g)"), parsed(3, "pound", "beef", "(1.4 kg)"))
            self.assertEqual((line["quantity"], line["note"]), (3, "(1.4 kg)"))
            self.assertEqual(said, ["Beef: 2 pound (905 g) -> 3 pound (1.4 kg)"])

    def test_an_ingredient_with_a_stale_second_size_is_by_hand(self):
        for way in ("to-original", "to-copy"):
            for before, after in ((parsed(2, "pound", "beef", "(905 g)"), parsed(3, "pound", "beef", "(905 g)")),
                                  (parsed(2, "pound", "beef", "905 g"), parsed(3, "pound", "beef", "905 g")),
                                  (parsed(1, "cup", "flour", "sifted (120 g)"), parsed(2, "cup", "flour", "sifted (120 g)")),
                                  ("2 pounds (905 g) beef", "3 pounds (905 g) beef"),
                                  ("2 lb/905 g beef", "3 lb/905 g beef"), ("1 cup (120 g) flour", "2 cups (120 g) flour")):
                _, line, plan = self.line(way, before, after)
                self.assertIsNone(line, (way, after))
                self.assertIn("do not match", plan["manual"])
        # the copy says one size, the original has the other one in its note
        for note in ("(905 g)", "905 g", "trimmed (905 g)"):
            _, line, plan = self.line("to-original", parsed(2, "pound", "beef"), parsed(3, "pound", "beef"),
                                      parsed(2, "pound", "beef", note))
            self.assertIsNone(line, note)
            self.assertIn("do not match", plan["manual"])

    def test_what_is_no_second_size_in_an_ingredient_goes_over(self):
        for note in ("(1 lb = 454 g)", "plus 50 g for the top", "(for 4 people)", "(8 oz each)", "trimmed"):
            _, line, plan = self.line("to-original", parsed(2, "pound", "beef", note), parsed(3, "pound", "beef", note))
            self.assertEqual((line or {}).get("quantity"), 3, plan)
        _, line, plan = self.line("to-original", parsed(2, "can", "tomatoes", "14 oz"), parsed(3, "can", "tomatoes", "14 oz"))
        self.assertEqual((line or {}).get("quantity"), 3, plan)

    def test_the_celsius_of_a_safe_temperature_is_a_warning_too(self):
        before, after = (recipe([f"Cook the chicken to at least 165°F ({c}°C)."]) for c in (74, 71))
        base = easy_sync.first_baseline(before, before, [{"from": 1, "kind": "action"}])
        both = easy_sync.carried(base, easy_sync.snap(before), easy_sync.snap(after))
        plan = easy_sync.plan_to_original(base, both, before, after)
        self.assertIn("warning", easy_sync.doubt(base, both, "to-original", plan, before, before))

    # --- more than one size in the bracket: "2 lb (32 oz / 905 g)" --------------------------------------

    def test_a_combined_bracket_goes_over_with_its_amount(self):
        self.assertEqual(add_other("2 lb", THREE), "2 lb (32 oz / 905 g)")
        for what in (THREE, OWN):
            for before, after in ((add_other(a, what), add_other(b, what)) for a, b in AMOUNTS):
                for way in ("to-original", "to-copy"):
                    with self.subTest(way=way, before=before, after=after):
                        said, text, plan = self.step(way, before, after)
                        self.assertEqual(said, [f"Step 1: {before} -> {after}"])
                        self.assertEqual(text, f"Use {after} for the dish.", plan)
                        self.assertEqual(plan["unsure"], "")
                        said, line, plan = self.line(way, f"{before} beef", f"{after} beef")
                        self.assertTrue(said)
                        self.assertEqual(line["note"], f"{after} beef", plan)

    def test_a_combined_bracket_in_the_note_of_an_ingredient(self):
        old, new = parsed(2, "pound", "beef", "(32 oz / 905 g)"), parsed(3, "pound", "beef", "(48 oz / 1.35 kg)")
        for way in ("to-original", "to-copy"):
            said, line, plan = self.line(way, old, new)
            self.assertEqual(said, ["Beef: 2 pound (32 oz / 905 g) -> 3 pound (48 oz / 1.35 kg)"])
            self.assertEqual((line["quantity"], line["note"]), (3, "(48 oz / 1.35 kg)"), plan)
            self.assertEqual(self.line(way, old, old)[0], [])
            for note in ("(32 oz / 905 g)", "(48 oz / 905 g)", "(32 oz / 1.35 kg)"):  # one or two of the three are old
                _, line, plan = self.line(way, old, parsed(3, "pound", "beef", note))
                self.assertIsNone(line, note)
                self.assertIn("do not match", plan["manual"])
            rule = "(1 lb = 16 oz = 454 g)"  # true for any amount
            _, line, plan = self.line(way, parsed(2, "pound", "beef", rule), parsed(3, "pound", "beef", rule))
            self.assertEqual((line["quantity"], line["note"]), (3, rule), plan)

    def test_only_one_size_of_a_combined_bracket_changed_is_by_hand(self):
        cases = (("2 lb (32 oz / 905 g)", ("3 lb (32 oz / 905 g)", "2 lb (48 oz / 905 g)", "2 lb (32 oz / 1.35 kg)",
                                           "3 lb (48 oz / 905 g)", "3 lb (32 oz / 1.35 kg)", "2 lb (48 oz / 1.35 kg)",
                                           "3 lb (905 g)", "3 lb (32 oz)")),
                 ("1.4 kg (1400 g / 3.1 lb)", ("2 kg (1400 g / 3.1 lb)", "1.4 kg (2000 g / 3.1 lb)", "1.4 kg (1400 g / 4.4 lb)")),
                 ("1 quart (4 cups / 945 ml)", ("2 quarts (4 cups / 945 ml)", "1 quart (8 cups / 945 ml)")),
                 ("2 lb (32 oz)", ("3 lb (32 oz)", "2 lb (48 oz)")))
        for way in ("to-original", "to-copy"):
            for before, afters in cases:
                for after in afters:
                    for other in (before, before.split(" (")[0]):
                        with self.subTest(way=way, before=before, after=after, other=other):
                            _, text, plan = self.step(way, before, after, other)
                            self.assertIsNone(text)
                            self.assertIn("do not match", plan["manual"])
                    _, line, plan = self.line(way, f"{before} beef", f"{after} beef")
                    self.assertIsNone(line, after)
                    self.assertIn("do not match", plan["manual"])

    def test_one_size_of_a_combined_bracket_corrected_goes_over(self):
        """The three still say the same, or do so only now."""
        for before, after in (("2 lb (32 oz / 905 g)", "2 lb (32 oz / 900 g)"), ("2 lb (32 oz / 1.35 kg)", "2 lb (32 oz / 905 g)"),
                              ("3 lb (32 oz / 1.35 kg)", "3 lb (48 oz / 1.35 kg)"), ("2 lb (48 oz / 1.35 kg)", "3 lb (48 oz / 1.35 kg)")):
            for way in ("to-original", "to-copy"):
                _, text, plan = self.step(way, before, after)
                self.assertEqual(text, f"Use {after} for the dish.", plan)

    def test_the_same_amount_with_other_sizes_in_the_bracket_is_no_change(self):
        every = ("2 lb", "2 lb (32 oz / 905 g)", "2 lb (905 g / 32 oz)", "2 pounds (32 ounces, 905 grams)", "2 lb (about 32 oz / 905 g)")
        pairs = [(a, b) for a in every for b in every]
        pairs += [(a, b) for one in ("2 lb (32 oz)", "2 lb (905 g)") for x in every for a, b in ((one, x), (x, one))]
        for way in ("to-original", "to-copy"):
            for before, after in pairs:
                with self.subTest(way=way, before=before, after=after):
                    said, text, plan = self.step(way, before, after)
                    self.assertEqual((said, text), ([], None))
                    self.assertTrue(plan.get("nothing"), plan)
                    self.assertEqual(self.line(way, f"{before} beef", f"{after} beef")[0], [])

    def test_the_other_one_has_fewer_or_more_sizes(self):
        """The new amount brings its own bracket. Nothing old stays, and auto asks when a bracket of another kind goes."""
        for way in ("to-original", "to-copy"):
            for before, after, other in (("2 lb (32 oz / 905 g)", "3 lb (48 oz / 1.35 kg)", "2 lb (905 g)"),
                                         ("2 lb (905 g)", "3 lb (1.35 kg)", "2 lb (32 oz / 905 g)"),
                                         ("2 lb (32 oz)", "3 lb (48 oz)", "2 lb (905 g)")):
                _, text, plan = self.step(way, before, after, other)
                self.assertEqual(text, f"Use {after} for the dish.", plan)
                self.assertIn("another second size", plan["unsure"])
            _, text, plan = self.step(way, "2 lb", "3 lb", "2 lb (32 oz / 905 g)")
            self.assertEqual(text, "Use 3 lb for the dish.")
            self.assertIn("32 oz / 905 g", plan["unsure"])

    # --- the same value edited in both --------------------------------------------------------------

    def test_edited_in_both_can_go_either_way(self):
        for was, original, copied in (("375°F", "400°F", "350°F"), ("375°F (190°C)", "400°F (200°C)", "350°F (175°C)"),
                                      ("2 pounds (905 g)", "3 pounds (1.4 kg)", "4 pounds (1.8 kg)"),
                                      ("20 minutes", "25 minutes", "30 minutes")):
            before, theirs, ours = (recipe([f"Use {x} for the dish, then wait."]) for x in (was, original, copied))
            _, plan = self.plan("to-original", before, ours, before, target_now=theirs)
            self.assertEqual(plan["changes"]["recipeInstructions"][0]["text"], f"Use {copied} for the dish, then wait.")

    def test_edited_in_both_and_unclear_which_one_is_by_hand(self):
        before = recipe(["Rest 10 minutes and bake 20 minutes."])
        for theirs in ("Rest 20 minutes and bake 30 minutes.", "Rest 10 minutes and bake it well.",
                       "Rest 20 minutes and bake 10 minutes."):
            _, plan = self.plan("to-original", before, recipe(["Rest 10 minutes and bake 25 minutes."]), before,
                                target_now=recipe([theirs]))
            self.assertIn("manual", plan, theirs)


class SizesTest(SafetyTest):
    """With the service: nothing with a stale size is written, also not by itself."""

    def sized(self, **changes):
        """Both say "2 pounds (905 g) beef" in a step."""
        return self.original_step("add 2 pounds (905 g) beef to the flour", ["Add 2 pounds (905 g) beef to the flour."],
                                  **changes)

    def test_auto_carries_both_sizes_or_asks(self):
        comp = self.sized(easy_sync="ask")
        comp = self.easy_only(easy_sync="auto", mealie_backup="daily", easy_sync_where="both")
        with self.backed():
            self.set_step(self.copied(), self.copy_step_with("beef"), "Add 3 pounds (1.4 kg) beef to the flour.")
            self.look(comp)
            self.assertEqual(self.texts(self.original())[1], "add 3 pounds (1.4 kg) beef to the flour")
            self.quiet(comp)
        self.set_step(self.copied(), self.copy_step_with("beef"), "Add 4 pounds (1.4 kg) beef to the flour.")
        item = self.asked_why(comp)
        self.assertEqual(easy_sync.ready_ways(item), [])
        self.assertIn("do not match", item["ways"]["to-original"]["manual"])

    def test_a_combined_bracket_goes_both_ways_and_dropping_one_size_is_no_offer(self):
        comp = self.original_step("add 2 pounds (32 oz / 905 g) beef to the flour",
                                  ["Add 2 pounds (32 oz / 905 g) beef to the flour."], easy_sync="ask")
        at = self.copy_step_with("beef")
        self.set_step(self.copied(), at, "Add 2 pounds (905 g) beef to the flour.")
        self.assertIsNone(self.look(comp))
        self.set_step(self.copied(), at, "Add 2 pounds (32 oz / 905 g) beef to the flour.")
        self.assertIsNone(self.look(comp))
        self.set_step(self.copied(), at, "Add 3 pounds (48 oz / 1.35 kg) beef to the flour.")
        self.assertIsNotNone(self.look(comp))
        self.yes(comp)
        self.assertEqual(self.texts(self.original())[1], "add 3 pounds (48 oz / 1.35 kg) beef to the flour")
        self.quiet(comp)
        self.set_step(self.original(), 1, "add 4 pounds (64 oz / 1.8 kg) beef to the flour")
        self.assertIsNotNone(self.look(comp))
        self.yes(comp)
        self.assertEqual(self.texts(self.copied())[at], "Add 4 pounds (64 oz / 1.8 kg) beef to the flour.")
        self.quiet(comp)

    def test_the_measurements_put_in_by_companion_are_no_offer_and_go_along_later(self):
        """The original is measured with one size, then again with the smaller unit too. The copy is left alone."""
        comp = self.original_step("add 2 pounds beef to the flour", ["Add 2 pounds beef to the flour."], easy_sync="ask")
        at = self.copy_step_with("beef")
        for settings, bracket in ((measure_feature.MeasureSettings(steps=True), "(905 g)"),
                                  (measure_feature.MeasureSettings(steps=True, smaller=True, bigger=True), "(32 oz / 905 g)")):
            measure_feature.write(comp.client, comp.store, comp.suggestions, self.original(), settings)
            self.assertEqual(self.texts(self.original())[1], f"add 2 pounds {bracket} beef to the flour")
            self.quiet(comp)
        self.set_step(self.copied(), at, "Add 3 pounds (48 oz / 1.35 kg) beef to the flour.")
        self.assertIsNotNone(self.look(comp))
        self.yes(comp)
        self.assertEqual(self.texts(self.original())[1], "add 3 pounds (48 oz / 1.35 kg) beef to the flour")
        self.quiet(comp)

    def test_auto_asks_before_it_takes_a_second_size_away(self):
        comp = self.sized(easy_sync="ask")
        comp = self.easy_only(easy_sync="auto", mealie_backup="daily", easy_sync_where="both")
        self.set_step(self.copied(), self.copy_step_with("beef"), "Add 2 pounds beef to the flour.")
        with self.backed():
            self.assertIsNone(self.look(comp))  # only wording
        self.set_step(self.copied(), self.copy_step_with("beef"), "Add 3 pounds beef to the flour.")
        self.asked_why(comp, "905 g")
        self.yes(comp)
        self.assertEqual(self.texts(self.original())[1], "add 3 pounds beef to the flour")

    def test_auto_does_not_put_a_stale_size_on_the_copy(self):
        comp = self.sized(easy_sync="ask")
        comp = self.easy_only(easy_sync="auto", mealie_backup="daily", easy_sync_where="both")
        self.ai.replies.append(answer({2: ["Add 3 pounds (905 g) beef to the flour."]}))
        self.set_step(self.original(), 1, "add 3 pounds (905 g) beef to the flour")
        item = self.asked_why(comp)
        self.assertEqual(easy_sync.ready_ways(item), [])

    def test_auto_asks_when_a_step_still_says_the_second_size(self):
        comp = self.pair_up()
        unit, food = self.fake.add_unit("pound"), self.fake.add_food("flour")
        for r in (self.original(), self.copied()):
            [line] = [i for i in r["recipeIngredient"] if "flour" in frozen(i)]
            line.update(quantity=2, unit=unit, food=food, note="(905 g)")
            self.saved(r)
        self.look(comp)
        self.item() and easy_sync.leave(self.store, self.queue, self.id)
        self.set_step(self.original(), 1, "add 905 g flour then bake 12 minutes at 350°F")
        self.ai.replies.append(answer({2: ["Add 905 g flour.", "Bake for 12 minutes at 350°F."]}))
        self.look(comp)
        self.yes(comp)
        comp = self.easy_only(easy_sync="auto", mealie_backup="daily", easy_sync_where="both")
        for r in (self.copied(),):
            [line] = [i for i in r["recipeIngredient"] if "flour" in frozen(i)]
            line.update(quantity=3, note="(1.4 kg)")
            self.saved(r)
        self.asked_why(comp, "old amount")

    def test_the_oven_edited_in_both_asks_which_one_and_both_can_be_chosen(self):
        for way, original, copied in (("to-original", "325°F", "325°F"), ("to-copy", "400°F", "400°F")):
            self.setUp()
            comp = self.pair_up()
            self.only_step(self.original(), 1, "350°F", "400°F")
            self.set_step(self.copied(), 3, "Bake for 12 minutes at 325°F.")
            self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 12 minutes at 400°F."]}))
            item = self.look(comp)
            self.assertEqual(sorted(easy_sync.ready_ways(item)), ["to-copy", "to-original"])
            self.assertTrue(easy_sync.card(item)["both"])
            self.assertEqual(easy_sync.card(item)["manual"], [])
            self.yes(comp, way=way)
            self.assertIn(original, self.texts(self.original())[1])
            self.assertTrue(any(copied in t and "Bake" in t for t in self.texts(self.copied())))
            self.quiet(comp)
            self.doCleanups()

    def test_an_ingredient_edited_in_both_can_go_either_way(self):
        for way, amount in (("to-original", 4), ("to-copy", 3)):
            self.setUp()
            comp = self.pair_up()
            self.set_flour(self.original(), 3)
            self.set_flour(self.copied(), 4)
            self.assertEqual(sorted(easy_sync.ready_ways(self.look(comp))), ["to-copy", "to-original"])
            self.yes(comp, way=way)
            self.assertEqual((self.flour(self.original()), self.flour(self.copied())), (amount, amount))
            self.quiet(comp)
            self.doCleanups()


# the tests of the other file are not run a second time from here
for _name in [n for n in dir(SafetyTest) if n.startswith("test_")]:
    if _name not in SizesTest.__dict__:
        setattr(SizesTest, _name, None)
del SafetyTest

if __name__ == "__main__":
    unittest.main()
