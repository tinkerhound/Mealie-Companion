"""The other system in brackets: what is added, how it is rounded, and above all what is left alone."""

import hashlib
import itertools
import random
import re
import time
import unittest

from companion.easy_values import agree, is_size, mismatch, values
from companion.measures import BOTH, KINDS, METRIC, US, What, add_other, other_amount, own_pairs, pairs, put_in, rule_for, says_own, without

SMALLER, BIGGER = What(other=False, smaller=True), What(other=False, bigger=True)
ALL = What(smaller=True, bigger=True)


class TextTests(unittest.TestCase):
    def check(self, cases, add=BOTH):
        for text, want in cases:
            with self.subTest(text):
                self.assertEqual(add_other(text, add), want)

    def same(self, texts, add=BOTH):
        self.check([(t, t) for t in texts], add)

    def test_temperatures(self):
        self.check([
            ("Bake at 350°F.", "Bake at 350°F (175°C)."), ("Bake at 350 °F", "Bake at 350 °F (175°C)"),
            ("Heat to 400F", "Heat to 400F (205°C)"), ("425 degrees Fahrenheit", "425 degrees Fahrenheit (220°C)"),
            ("350-375°F", "350-375°F (175-190°C)"), ("375 degrees F for 10 minutes", "375 degrees F (190°C) for 10 minutes"),
            ("180°C", "180°C (350°F)"), ("200 C", "200 C (390°F)"), ("160 to 180°C", "160 to 180°C (325-350°F)")])

    def test_meat_and_sugar_to_one_degree(self):
        self.check([("until 165°F", "until 165°F (74°C)"), ("until 145°F", "until 145°F (63°C)"), ("until 160°F", "until 160°F (71°C)"),
                    ("until 74°C", "until 74°C (165°F)"), ("soft ball, 235°F", "soft ball, 235°F (113°C)")])

    def test_sizes(self):
        self.check([
            ("a 9x13-inch pan", "a 9x13-inch (23x33 cm) pan"), ('a 9 x 13" pan', 'a 9 x 13" (23x33 cm) pan'),
            ('an 8"x8" pan', 'an 8"x8" (20x20 cm) pan'), ("9 by 5 inch tin", "9 by 5 inch (23x13 cm) tin"),
            ("9x13x2-inch", "9x13x2-inch (23x33x5 cm)"), ("a 9-inch pie plate", "a 9-inch (23 cm) pie plate"),
            ("1-inch pieces", "1-inch (2.5 cm) pieces"), ("1/4 inch thick", "1/4 inch (0.6 cm) thick"),
            ("a 23x33 cm tin", "a 23x33 cm (9x13 inches) tin"), ("a 20 cm tin", "a 20 cm (8 inches) tin"),
            ("5 mm thick", "5 mm (1/4 inch) thick")])

    def test_weights(self):
        self.check([
            ("Brown 1 lb beef", "Brown 1 lb (455 g) beef"), ("2 pounds", "2 pounds (905 g)"), ("3 lbs", "3 lbs (1.35 kg)"),
            ("8 oz. cream cheese", "8 oz. (225 g) cream cheese"), ("Add 8 oz. Stir.", "Add 8 oz (225 g). Stir."),
            ("a 14-oz can", "a 14-oz (395 g) can"), ("1/4 oz yeast", "1/4 oz (7 g) yeast"), ("2-3 pounds", "2-3 pounds (0.9-1.35 kg)"),
            ("500 g flour", "500 g (1.1 lb) flour"), ("100g butter", "100g (3.5 oz) butter"), ("1.5 kg", "1.5 kg (3.3 lb)"),
            ("1,000 g", "1,000 g (2.2 lb)")])

    def test_volumes(self):
        self.check([
            ("1 cup milk", "1 cup (240 ml) milk"), ("1 1/2 cups", "1 1/2 cups (360 ml)"), ("1½ cups", "1½ cups (360 ml)"),
            ("½ cup", "½ cup (120 ml)"), ("1-1/2 cups", "1-1/2 cups (360 ml)"), ("1/2 to 1 cup", "1/2 to 1 cup (120-240 ml)"),
            ("6 cups", "6 cups (1.45 l)"), ("4 fl oz", "4 fl oz (120 ml)"), ("1 quart", "1 quart (945 ml)"),
            ("250 ml water", "250 ml (1 cup) water"), ("100 ml", "100 ml (3.5 fl oz)"), ("15 ml", "15 ml (1 tbsp)"),
            ("5 ml", "5 ml (1 tsp)"), ("1 L", "1 L (4 1/4 cups)"), ("2 dl", "2 dl (7 fl oz)")])

    def test_inside_brackets(self):
        self.check([("1 can (14 oz) tomatoes", "1 can (14 oz / 395 g) tomatoes")])

    def test_ozs_is_oz(self):
        for n in ("5 {}", "6½ {} suet", "6 1/2 {} suet", "8 {}. cream cheese", "4-5 {} nuts", "8 fl {} milk", "1 cup (8 {}) sugar", "16 {} (455 g)"):
            for add in (BOTH, METRIC, US):
                self.assertEqual(add_other(n.format("ozs"), add), add_other(n.format("oz"), add).replace(n.split("{")[0] + "oz", n.split("{")[0] + "ozs", 1), n)
        self.check([("5 ozs suet", "5 ozs (140 g) suet")])

    def test_left_alone(self):
        self.same([
            "", "Mix.", "Bake 10 to 12 minutes.", "2 tablespoons oil and 1 tsp salt", "Set to 350 degrees", "a 9x13 pan", "at 350°",
            "2 c sugar", "1 1/2 c flour", "1,5 kg", "see https://example.com/8-oz-steak/350F", "3-2 cups", "0 g", "1/0 cup", "gas mark 4",
            "4 goose eggs", "2 large eggs", "Step 2: Cover", "vitamin 12 c", "one cup of tea", "5 litersomething"])

    def test_the_other_one_is_there_already(self):
        self.same([
            "350°F (175°C)", "350°F/180°C", "175°C (350°F)", "350°F or 175°C", "350 °F / 177 °C", "8 oz (225 g)", "8 oz. (225g)", "225 g/8 oz",
            "1 cup (about 240 ml)", "1 cup, 240 ml", "9x13-inch (23x33 cm)", "350-375°F (175-190°C)", "1 can (14 oz / 395 g)"])
        self.check([("350°F (175°C), then 400°F", "350°F (175°C), then 400°F (205°C)"),
                    ("1 lb beef and 200 g ham", "1 lb (455 g) beef and 200 g (7 oz) ham")])

    def test_what_recipe_sites_write(self):
        self.same([
            "Preheat to 350 degrees F (175 degrees C).", "350 degrees F/180 degrees C", "350˚F (175˚C)", "350°F / 175°C / gas 4", "180C/350F/gas 4",
            "9x13-inch/23x33cm pan", "9- by 13-inch (23- by 33-cm) pan", "9-inch (23-cm) tin", "1 (14.5 ounce/411g) can", "2 lb [900 g] beef",
            "1 cup (120 g) flour", "120 g (1 cup) flour", "1 cup / 120g / 4 oz flour", "1 cup (8 oz / 225 g) butter", "25 g (2 tbsp) butter",
            "1 cup plus 2 tablespoons (150 g) flour", "½ cup (120ml) milk", "1 cup or 240 ml milk", "1 cup (240 ml, 8 fl oz)"])
        self.check([("350˚F", "350˚F (175°C)"), ("a 9- by 13-inch pan", "a 9- by 13-inch (23x33 cm) pan"),
                    ("a 7- or 8-inch log", "a 7- or 8-inch (18-20 cm) log"), ("8- to 10-inch", "8- to 10-inch (20-25 cm)"),
                    ("9-inch by 13-inch", "9-inch (23 cm) by 13-inch (33 cm)"),
                    ("1 cup plus 2 tablespoons flour", "1 cup (240 ml) plus 2 tablespoons flour"),
                    ("200 g ham, 1 cup milk", "200 g (7 oz) ham, 1 cup (240 ml) milk")])

    def test_a_second_size_that_does_not_match_gets_no_third(self):
        self.same([
            "3 pounds (905 g) beef", "3 pounds beef (905 g)", "2 pounds beef (905 g)", "3 pounds of the good beef (905 g)",
            "3 pounds (905 g, trimmed) beef", "3 pounds (trimmed, 905 g) beef", "3 pounds (that is 905 g) beef", "3 lb/900 g beef",
            "500 g (3 lb) flour", "1½ cups (240 ml) milk", "1 cup flour (120 g)", "2-3 pounds chicken (500 g)", "a 12-inch round pan (23 cm)",
            "a 9x13-inch pan (20x20 cm)", "400°F (175°C)", "400°F oven (175°C)", "2 pounds (2 x 450 g)"])
        self.check([("1 lb beef and carrots (200 g)", "1 lb (455 g) beef and carrots (200 g / 7 oz)"),
                    ("8 oz tuna (400 g can)", "8 oz (225 g) tuna (400 g / 14 oz can)"),
                    ("2 pounds beef (200 g per person)", "2 pounds (905 g) beef (200 g / 7 oz per person)")])

    def test_which_sizes_go_together(self):
        for text, want in (
                ("3 pounds (905 g) beef", [("3 pounds", "905 g")]), ("3 pounds beef (905 g)", [("3 pounds", "905 g")]),
                ("3 lb/900 g for the stew", [("3 lb", "900 g")]), ("2 cups and 2 tablespoons (150 ml)", [("2 cups plus 2 tablespoons", "150 ml")]),
                ("1 lb/455 g, 8 oz/225 g", [("1 lb", "455 g"), ("8 oz", "225 g")]),
                ("350°F (175°C) or 400°F (205°C)", [("350°F", "175°C"), ("400°F", "205°C")]),
                ("3 pounds (905 g each)", []), ("2 pounds (2 x 450 g)", []), ("a 9-inch (5 cm deep) tin", []), ("180°C fan (400°F)", []), ("200 g ham, 1 cup milk", []),
                ("1 cup milk plus 2 tablespoons (270 ml)", [])):
            with self.subTest(text):
                self.assertEqual([(p.first, p.second) for p in pairs(text)], want)

    def test_twice_is_the_same_as_once(self):
        for text in ("Bake at 350°F in a 9x13-inch pan with 1 cup milk, 8 oz. cheese and 200 g ham.", "1 can (14 oz) and 2-3 lbs, 20 cm",
                     'an 8"x8" pan, 1½ cups, 15 ml'):
            once = add_other(text)
            self.assertEqual(add_other(once), once)
            self.assertNotEqual(once, text)

    def test_one_direction(self):
        text = "1 lb beef and 200 g ham at 180°C"
        self.assertEqual(add_other(text, METRIC), "1 lb (455 g) beef and 200 g ham at 180°C")
        self.assertEqual(add_other(text, US), "1 lb beef and 200 g (7 oz) ham at 180°C (350°F)")

    def test_a_long_strange_text_is_quick(self):
        start = time.monotonic()
        for text in ("1 " * 20000, "1/" * 20000, "1 cup - " + ", " * 20000, "9x" * 20000, "1,111" * 8000):
            add_other(text)
        self.assertLess(time.monotonic() - start, 5)


class IngredientTests(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(rule_for({"name": "pound"}), "1 lb = 454 g")
        self.assertEqual(rule_for({"name": "Cups"}), "1 cup = 240 ml")
        self.assertEqual(rule_for({"name": "my own", "abbreviation": "kg"}), "1 kg = 2.2 lb")
        self.assertEqual(rule_for({"name": "fluid ounce"}), "1 fl oz = 30 ml")
        for unit in (None, {}, {"name": "teaspoon"}, {"name": "tablespoon"}, {"name": "clove"}, {"name": "inch"}, {"name": None}):
            self.assertEqual(rule_for(unit), "")
        self.assertEqual((rule_for({"name": "pound"}, US), rule_for({"name": "gram"}, METRIC)), ("", ""))

    def test_amounts(self):
        self.assertEqual(other_amount(2, {"name": "pound"}), "905 g")
        self.assertEqual(other_amount(1.333, {"name": "cup"}), "320 ml")
        self.assertEqual(other_amount(500, {"name": "gram"}), "1.1 lb")
        for quantity in (None, 0, -1, "2", True):
            self.assertEqual(other_amount(quantity, {"name": "pound"}), "")
        self.assertEqual(other_amount(2, {"name": "clove"}), "")

    def test_smaller_and_bigger(self):
        for quantity, unit, want in ((1.4, "kg", "1400 g / 3.1 lb"), (1500, "gram", "1.5 kg / 3.3 lb"), (200, "gram", "7 oz"), (2, "pound", "32 oz / 905 g"),
                                     (32, "ounce", "2 lb / 905 g"), (1.5, "liter", "1500 ml / 6 1/4 cups"), (4, "cup", "1 quart / 960 ml"),
                                     (1, "quart", "4 cups / 945 ml"), (1, "cup", "240 ml"), (2, "clove", "")):
            self.assertEqual(other_amount(quantity, {"name": unit}, ALL), want)
        self.assertEqual((other_amount(2, {"name": "pound"}, SMALLER), other_amount(2, {"name": "pound"}, BIGGER)), ("32 oz", ""))

    def test_rules_with_smaller_and_bigger(self):
        for quantity, unit, want in ((1.4, "kg", "1 kg = 1000 g = 2.2 lb"), (1500, "gram", "1000 g = 1 kg = 2.2 lb"), (200, "gram", "100 g = 3.5 oz"),
                                     (2, "pound", "1 lb = 16 oz = 454 g"), (32, "ounce", "16 oz = 1 lb = 454 g"), (4, "cup", "4 cups = 1 quart = 945 ml"),
                                     (1, "quart", "1 quart = 4 cups = 945 ml"), (2, "tablespoon", "")):
            self.assertEqual(rule_for({"name": unit}, ALL, quantity), want)
        self.assertEqual(rule_for({"name": "pound"}, SMALLER, 2), "1 lb = 16 oz")
        self.assertEqual(rule_for({"name": "ounce"}, What(add=US, bigger=True), 32), "16 oz = 1 lb")

    def test_the_words_have_it_in_the_same_system(self):
        pound = {"name": "pound"}
        for text, want in (("(32 oz)", ""), ("905 g", None), ("about 24 oz", "24 oz"), ("plus 8 oz for the top", None), ("2 lb", None), ("lean", None)):
            self.assertEqual(says_own(2, pound, text), want, text)


NUMBERS = ("1", "2", "4", "16", "32", "0.5", "1.5", "250", "1,000", "1 1/2", "½", "2-3", "1 to 2")
UNITS = ("oz", "ounces", "pounds", "lb", "g", "kg", "cups", "pint", "quarts", "gallon", "ml", "dl", "l", "fl oz", "inch", "cm", "mm", "tbsp", "tsp", "cloves")


def as_before() -> dict[str, str]:
    """What the settings of before give, by unit: a short sum of many texts."""
    out = {}
    more = ["Bake at {n}°F", "{n} °C", "a {n}x13-inch pan", "a 3{n} x 20 cm tin", "350°F/180°C or {n}°F"]
    for unit in (*UNITS, ""):
        shapes = more if not unit else [f"{{n}} {unit} flour", f"a {{n}}-{unit} thing. Stir.", f"1 can ({{n}} {unit}) beans", f"{{n}} {unit}. Then 3 cups milk at 350°F",
                                        f"{{n}} {unit} plus 2 tablespoons", f"3 pounds (905 g) beef, {{n}} {unit} ham", f"{{n}} {unit} beef (3 kg per person)"]
        said = [add_other(shape.format(n=n), add) for shape in shapes for n in (*NUMBERS, "350", "180-200", "9") for add in (BOTH, METRIC, US)
                if unit != "g" or n not in ("1", "0.5", "½", "1 to 2")]  # that was "0 oz"
        lines = [f"{other_amount(q, {'name': unit}, add)}|{rule_for({'name': unit}, add)}" for q in (1.5, 1.667, 2, 16, 750, 2000) for add in (BOTH, METRIC, US)]
        out[unit] = hashlib.sha256("\n".join(said + lines).encode()).hexdigest()[:10]
    return out


class WhatTests(unittest.TestCase):
    """The other system, smaller units and bigger units: each on its own switch."""

    def check(self, what, cases):
        for text, want in cases:
            with self.subTest(text):
                self.assertEqual(add_other(text, what), want)
                self.assertEqual(add_other(want, what), want)

    def test_nothing_changes_for_the_settings_there_were(self):
        """Made with the code of before there was anything but the other system."""
        self.assertEqual(as_before(), BEFORE)

    def test_smaller_units_alone(self):
        self.check(SMALLER, [
            ("1.4 kg", "1.4 kg (1400 g)"), ("1.5 l", "1.5 l (1500 ml)"), ("2 dl", "2 dl (200 ml)"), ("½ kg", "½ kg (500 g)"),
            ("2 lb", "2 lb (32 oz)"), ("1 1/2 pounds beef", "1 1/2 pounds (24 oz) beef"), ("2-3 pounds", "2-3 pounds (32-48 oz)"),
            ("1 quart stock", "1 quart (4 cups) stock"), ("1 pint", "1 pint (2 cups)"), ("1 gallon", "1 gallon (4 quarts)"),
            ("1 (2 lb) roast", "1 (2 lb / 32 oz) roast"),
            *((t, t) for t in ("200 g", "1500 g", "32 oz", "1 cup", "1/4 cup", "2 tbsp", "350°F", "a 9-inch pan", "2 cm", "20 kg"))])

    def test_bigger_units_alone(self):
        self.check(BIGGER, [
            ("1500 g", "1500 g (1.5 kg)"), ("2000 ml", "2000 ml (2 l)"), ("1,250 g", "1,250 g (1.25 kg)"), ("15 dl", "15 dl (1.5 l)"),
            ("32 oz", "32 oz (2 lb)"), ("a 28-ounce can", "a 28-ounce (1.75 lb) can"), ("4 cups", "4 cups (1 quart)"),
            ("6 cups", "6 cups (1 1/2 quarts)"), ("2 pints", "2 pints (1 quart)"), ("4 quarts", "4 quarts (1 gallon)"), ("12 fl oz", "12 fl oz (1 1/2 cups)"),
            ("800-1200 g", "800-1200 g (0.8-1.2 kg)"),
            *((t, t) for t in ("200 g", "750 g", "1.4 kg", "17 oz", "8 oz", "2 lb", "5 cups", "3 cups", "350°F", "100-1000 g", "50 mm"))])

    def test_all_together_in_one_bracket(self):
        self.check(ALL, [
            ("1.4 kg", "1.4 kg (1400 g / 3.1 lb)"), ("2 lb", "2 lb (32 oz / 905 g)"), ("1500 g", "1500 g (1.5 kg / 3.3 lb)"),
            ("32 oz", "32 oz (2 lb / 905 g)"), ("1 quart", "1 quart (4 cups / 945 ml)"), ("200 g", "200 g (7 oz)"), ("1 cup", "1 cup (240 ml)"),
            ("350°F in a 9x13-inch pan", "350°F (175°C) in a 9x13-inch (23x33 cm) pan"), ("8 oz. cheese", "8 oz. (225 g) cheese"),
            ("1 (2 lb) roast", "1 (2 lb / 32 oz / 905 g) roast")])

    def test_each_switch_is_on_its_own(self):
        """Any mix is just the sum of what each one gives alone: none needs or stops another one."""
        for unit, number in itertools.product(UNITS, NUMBERS):
            text = f"{number} {unit}"
            alone = [re.sub(r"^\(|\)$", "", add_other(text, what)[len(text):].strip()) for what in (SMALLER, BIGGER, What())]
            for on in itertools.product((False, True), repeat=3):
                want = " / ".join(x for x, wanted in zip(alone, on) if wanted and x)
                self.assertEqual(add_other(text, What(smaller=on[0], bigger=on[1], other=on[2])), f"{text} ({want})" if want else text)

    def test_which_system_is_only_about_the_other_one(self):
        self.check(What(add=METRIC, smaller=True), [("1.4 kg and then 2 lb", "1.4 kg (1400 g) and then 2 lb (32 oz / 905 g)")])
        self.check(What(add=US, smaller=True), [("1.4 kg and then 2 lb", "1.4 kg (1400 g / 3.1 lb) and then 2 lb (32 oz)")])

    def test_which_kinds(self):
        text = "2 lb beef, 1 quart stock, 350°F, a 9-inch pan"
        for kind, want in (("weight", "2 lb (32 oz / 905 g) beef, 1 quart stock, 350°F, a 9-inch pan"),
                           ("volume", "2 lb beef, 1 quart (4 cups / 945 ml) stock, 350°F, a 9-inch pan"),
                           ("temperature", "2 lb beef, 1 quart stock, 350°F (175°C), a 9-inch pan"),
                           ("length", "2 lb beef, 1 quart stock, 350°F, a 9-inch (23 cm) pan")):
            self.check(What(smaller=True, bigger=True, kinds=(kind,)), [(text, want)])
            self.assertEqual(other_amount(2, {"name": "pound"}, What(kinds=(kind,))), "905 g" if kind == "weight" else "")
        self.assertEqual([What(kinds=()).nothing, What(other=False).nothing, What(other=False, smaller=True, kinds=("length",)).nothing, SMALLER.nothing, What().nothing],
                         [True, True, True, False, False])

    def test_never_the_same_size_twice(self):
        for what in (What(), SMALLER, BIGGER, ALL):
            self.check(what, [(t, t) for t in (
                "1 pound (16 ounces, 455 g) beef", "1 cup (2 sticks / 226 g) butter", "8-ounce packages (225 g each) cream cheese",
                "2 8-ounce packages (225 g)", "1 (8-ounce) package (225 g)", "1.4 kg (1400 g / 3 lb)", "1.4 kg (3 lb)", "1 cup (2 sticks, 226 g)",
                "1 pound beef (16 ounces, 455 g)", "2 lb (32 oz / 905 g)", "1 cup (2 sticks or 226 g)")])
        self.check(What(), [("1 pound (16 ounces) beef", "1 pound (16 ounces / 455 g) beef"), ("1.4 kg (1400 g)", "1.4 kg (1400 g / 3.1 lb)"),
                            ("4 cups (1 quart)", "4 cups (1 quart / 945 ml)")])
        self.check(ALL, [("1 pound (16 ounces) beef", "1 pound (16 ounces / 455 g) beef"), ("1.4 kg (1400 g)", "1.4 kg (1400 g / 3.1 lb)")])
        self.check(SMALLER, [("1.4 kg (1400 g)", "1.4 kg (1400 g)"), ("1 lb 8 oz beef", "1 lb 8 oz beef")])
        # another amount stays another amount
        self.check(What(), [("8 oz tuna (400 g can)", "8 oz (225 g) tuna (400 g / 14 oz can)"), ("4 cups (1 cup per person, 50 g nuts)", "4 cups (960 ml) (1 cup / 240 ml per person, 50 g / 2 oz nuts)")])

    def test_never_two_brackets_side_by_side(self):
        belongs = [("Melt 1 cup (8 oz) butter.", "Melt 1 cup (8 oz / 225 g) butter."), ("1 cup (8 oz, softened) butter", "1 cup (8 oz / 225 g, softened) butter"),
                   ("1 cup (about 8 oz) butter", "1 cup (about 8 oz / 225 g) butter"), ("1 cup (2 sticks, 8 oz) butter", "1 cup (2 sticks, 8 oz / 225 g) butter"),
                   ("250 ml (225 g) butter", "250 ml (225 g / 8 oz) butter"), ("8 oz. (1 cup) cheese", "8 oz. (1 cup / 240 ml) cheese"),
                   ("1-2 cups (8-16 oz) milk", "1-2 cups (8-16 oz / 225-455 g) milk"),
                   ("1 cup (8 oz) butter and 2 cups flour", "1 cup (8 oz / 225 g) butter and 2 cups (480 ml) flour")]
        nothing = [(t, t) for t in (
            "1 cup (8 oz each) tubs", "1 cup (from an 8 oz block) cheese", "1 cup (2 lb) feathers", "350°F (375°F)", "1 cup (2 sticks) butter",
            "1 cup (packed by hand) sugar", "1 cup (4 oz / 113 g) flour", "1 cup (240 g / 8 oz) milk", "1 cup [scant] sugar")]
        apart = [("1 cup butter (8 oz)", "1 cup (240 ml) butter (8 oz / 225 g)"), ("1 can (14 oz, drained) beans", "1 can (14 oz / 395 g, drained) beans"),
                 ("1 cup/8 oz butter", "1 cup (240 ml)/8 oz (225 g) butter")]
        self.check(What(), belongs + nothing + apart)
        self.check(ALL, [("2 cups (16 oz) milk", "2 cups (16 oz / 1 lb / 455 g) milk"), ("1 lb (2 cups) butter", "1 lb (2 cups / 480 ml) butter")] + nothing[3:])
        self.check(What(kinds=("volume",)), [("1 cup (8 oz) butter", "1 cup (8 oz) butter")])

    def test_next_to_a_bracket_that_only_describes(self):
        for what, rows in ((What(), (
                ("Add 1 cup (packed) sugar.", "Add 1 cup (240 ml) (packed) sugar."), ("1 cup [packed] sugar", "1 cup (240 ml) [packed] sugar"),
                ("2 cups (lightly packed, chopped) basil", "2 cups (480 ml) (lightly packed, chopped) basil"),
                ("8 oz. (softened) cream cheese", "8 oz. (225 g) (softened) cream cheese"), ("1 cup (240 ml) (packed) sugar", "1 cup (240 ml) (packed) sugar"),
                # the size is there, further on, or it is another amount
                ("1 cup (packed) brown sugar (7 oz / 200 g)", "1 cup (packed) brown sugar (7 oz / 200 g)"), ("1 cup (packed) and a half", "1 cup (packed) and a half"),
                ("1 cup (not packed) sugar", "1 cup (not packed) sugar"), ("1 cup (packed, plus more) sugar", "1 cup (packed, plus more) sugar"))),
                (What(METRIC), (("1 cup (packed) sugar", "1 cup (240 ml) (packed) sugar"), ("1 kg (peeled) potatoes", "1 kg (peeled) potatoes"))),
                (What(US), (("1 cup (packed) sugar", "1 cup (packed) sugar"), ("1 kg (peeled) potatoes", "1 kg (2.2 lb) (peeled) potatoes"))),
                (What(kinds=("weight",)), (("1 cup (packed) sugar", "1 cup (packed) sugar"),)),
                (ALL, (("1 kg (peeled and diced) potatoes", "1 kg (1000 g / 2.2 lb) (peeled and diced) potatoes"),))):
            self.check(what, rows)
            self.check(what, [(want, want) for _, want in rows])

    def test_a_temperature_for_another_case(self):
        rows = [("Bake at 350°F (375°F for glass).", "Bake at 350°F (175°C) (375°F / 190°C for glass)."),
                ("350°F (375°F for a dark pan)", "350°F (175°C) (375°F / 190°C for a dark pan)"), ("180°C (160°C fan)", "180°C (350°F) (160°C / 325°F fan)"),
                ("180°C (fan 160°C)", "180°C (350°F) (fan 160°C / 325°F)"),
                ("350°F (or 325°F in a convection oven)", "350°F (175°C) (or 325°F / 165°C in a convection oven)"),
                ("350-375°F (400°F for glass pans)", "350-375°F (175-190°C) (400°F / 205°C for glass pans)")]
        stay = ["350°F (160°C fan)", "350°F (375°F for 10 minutes)", "350°F (not 375°F for glass)", "350°F (175°C) (375°F for glass)", "350°F/180°C (160°C fan)",
                "180°C (160°C fan), Gas Mark 4 or 350°F", "350°F (350°F for glass)", "350°F (375°F for glass, 400°F for metal)"]
        for what in (What(), ALL, What(METRIC), What(US)):
            for text, want in rows:
                want = text if what.add == METRIC and "°C" in text or what.add == US and "°F" in text else want
                self.check(what, [(text, want), (want, want)])
        self.check(What(), [(t, t) for t in stay])
        self.assertEqual([(p.first, p.second) for p in pairs(rows[0][1])], [("350°F", "175°C"), ("375°F", "190°C")])

    def test_never_nothing_as_a_size(self):
        for what in (What(), ALL):
            self.check(what, [("1 g salt", "1 g salt"), ("1 to 2 g yeast", "1 to 2 g yeast"), ("2 g yeast", "2 g (0.1 oz) yeast")])
        self.assertEqual(other_amount(1, {"name": "gram"}), "")

    def test_what_was_put_in_can_be_found_again(self):
        for text in ("2 lb beef, 2 lb pork, then 2 lb veal", "1 can (32 oz / 9 mm) and (2 cups each)", "Add 2 lb. Stir. 1500 g (1 stick)", "a (2 lb) roast (lean), 8 oz. ham"):
            for what in (What(), SMALLER, BIGGER, ALL):
                pieces = put_in(text, add_other(text, what))
                self.assertEqual(without(add_other(text, what), pieces), text)
        self.assertEqual(put_in("1 can (2 lb) of 1 kg", add_other("1 can (2 lb) of 1 kg", ALL)), ["/ 32 oz / 905 g", "(1000 g / 2.2 lb)"])
        self.assertIsNone(put_in("2 lb beef", "2 lb pork (905 g)"))

    def test_two_that_do_not_match_get_no_third(self):
        for what in (SMALLER, BIGGER, ALL):
            self.check(what, [("2 kg (1400 g)", "2 kg (1400 g)"), ("3 pounds (16 ounces) beef", "3 pounds (16 ounces) beef")])
        self.assertEqual(own_pairs("2 kg (1400 g) and 1 lb (16 oz)"), ([("1 lb", "16 oz")], [("2 kg", "1400 g")]))

    def test_easy_copies_understand_the_bracket(self):
        """``easy_values`` pairs sizes for syncing an easy copy: the whole bracket belongs to the amount."""
        for text in ("1.4 kg (1400 g / 3 lb)", *(add_other(t, ALL) for t in ("1.4 kg", "1500 g", "2 lb", "32 oz", "2-3 pounds", "1 quart", "3 pints", "1 gallon",
                                                                                 "4 cups", "1½ l", "2 dl", "12 fl oz", "28-ounce"))):
            with self.subTest(text):
                rows = values(f"Brown {text} of it.")["amounts"]
                self.assertEqual([(len(r.second.spans), r.said) for r in rows], [(2, text)])
                self.assertTrue(all(agree(rows[0].size, x) for x in rows[0].second.sizes))
                self.assertEqual(mismatch("", text), "")
                self.assertTrue(is_size(text))
        self.assertEqual(mismatch("1.4 kg (1400 g / 3 lb)", "2 kg (1400 g / 3 lb)"), "2 kg (1400 g / 3 lb)")
        self.assertEqual(mismatch("", "1.4 kg (1400 g / 5 lb)"), "1.4 kg (1400 g / 5 lb)")

    def test_a_few_thousand_random_texts(self):
        chance = random.Random(7)
        for _ in range(3000):
            bits = [f"{chance.choice(NUMBERS)} {chance.choice(UNITS)}" for _ in range(chance.choice((1, 2, 3)))]
            text = bits[0] + "".join(chance.choice((" ({})", " / {}", " beef and {}", ", {}", " plus {}", " beef ({} each)", " (1 stick, {})")).format(b) for b in bits[1:])
            kinds = tuple(k for k in KINDS if chance.random() < 0.8)
            what = What(chance.choice((BOTH, METRIC, US)), *(chance.random() < 0.6 for _ in range(3)), kinds)
            once = add_other(text, what)
            self.assertEqual(add_other(once, what), once, (text, what))
            self.assertLessEqual(max(x.count(" / ") for x in re.findall(r"\([^()]*\)", once) or [""]), 5, once)


BEFORE = {"oz": "0a2c97669d", "ounces": "58c07025c3", "pounds": "e83395e250", "lb": "e89524b2c4", "g": "e94e5b0d3d",
          "kg": "d5a08cf4f3", "cups": "6c1179b3f3", "pint": "8b1a95b71a", "quarts": "02712d4c05", "gallon": "d5dbfafc54",
          "ml": "76b26b3918", "dl": "fa046a9c1b", "l": "3652e8dcff", "fl oz": "f68d90c827", "inch": "f6ac5094bb",
          "cm": "3a1fdeea55", "mm": "6a340efa53", "tbsp": "a2b6455472", "tsp": "e1e8466831", "cloves": "aaed59218f",
          "": "eb7c8a209d"}


if __name__ == "__main__":
    unittest.main()
