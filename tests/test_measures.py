"""The other system in brackets: what is added, how it is rounded, and above all what is left alone."""

import time
import unittest

from companion.measures import BOTH, METRIC, US, add_other, other_amount, pairs, rule_for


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


if __name__ == "__main__":
    unittest.main()
