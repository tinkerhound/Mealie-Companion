"""Amounts and times as people and recipe sites write them. A wrong size is worse than none, so every answer here is worked out by
hand (what the number is), or by ``second_reader`` below, which shares no code with Companion."""

import random
import re
import unittest
from fractions import Fraction as F

from companion import measure_again, servings
from companion.easy_sync import READS, _upgraded, snap
from companion.easy_values import mismatch, values
from companion.measure_feature import MeasureSettings, Wrote, _line, _words, plan
from companion.measures import What, add_other, behind
from companion.mixed_numbers import joined, spoken
from companion.step_times import stated

# How a number is written, and what it is: the lowest and the highest.
WRITTEN = [
    ("2 and 1/2", 2.5), ("2 And 1/2", 2.5), ("2 & 1/2", 2.5), ("2&1/2", 2.5), ("2 and ½", 2.5), ("2 & ½", 2.5), ("2 1/2", 2.5), ("2  1/2", 2.5), ("2½", 2.5),
    ("2 ½", 2.5), ("2-1/2", 2.5), ("2–1/2", 2.5), ("2‑1/2", 2.5), ("2-½", 2.5), ("2.5", 2.5), ("2 1⁄2", 2.5), ("2 and 1⁄2", 2.5), ("2-1⁄2", 2.5), ("2 1∕2", 2.5),
    ("2 1 / 2", 2.5), ("1/2", .5), ("1⁄2", .5), ("1∕2", .5), ("1 / 2", .5), ("1 ⁄ 2", .5), ("½", .5), ("0.5", .5), ("3/4", .75), ("¾", .75), ("1 and 3/4", 1.75),
    ("1 & ¾", 1.75), ("1-3/4", 1.75), ("1 3⁄4", 1.75), ("1¼", 1.25), ("1 and 1/4", 1.25), ("3 and 1/8", 3.125), ("5", 5), ("12", 12), ("10 and 1/2", 10.5),
    ("1-1/2 to 2", 1.5, 2), ("1 1/2 to 2", 1.5, 2), ("1½ to 2", 1.5, 2), ("1½-2", 1.5, 2), ("1 1/2-2", 1.5, 2), ("1-1/2-2", 1.5, 2), ("1 and 1/2 to 2", 1.5, 2),
    ("1 to 1-1/2", 1, 1.5), ("1 to 1 1/2", 1, 1.5), ("1 to 1½", 1, 1.5), ("1-1½", 1, 1.5), ("1-1 1/2", 1, 1.5), ("1 to 1 and 1/2", 1, 1.5), ("1 or 1 1/2", 1, 1.5),
    ("2-1/2 to 3", 2.5, 3), ("2 1⁄2 to 3", 2.5, 3), ("2½–3", 2.5, 3), ("2 1/2 – 3", 2.5, 3), ("2 1/2 — 3", 2.5, 3), ("2 1/2 or 3", 2.5, 3), ("2 and ½ or 3", 2.5, 3),
    ("1/2 to 3/4", .5, .75), ("1/2-3/4", .5, .75), ("½-¾", .5, .75), ("½ to 1", .5, 1), ("1/4 to 1/2", .25, .5), ("1⁄4-1⁄2", .25, .5), ("2-3", 2, 3), ("2 to 3", 2, 3),
    ("2 - 3", 2, 3), ("3 to 3 and 1/2", 3, 3.5), ("1-1/2 to 2-1/2", 1.5, 2.5), ("1 1/2-2 1/2", 1.5, 2.5), ("1½ to 2½", 1.5, 2.5), ("between 2 and 3", 2, 3),
    ("between 1 1/2 and 2", 1.5, 2), ("between 2 and 2 and 1/2", 2, 2.5)]
# How much one is, from a kitchen handbook: grams, millilitres, centimetres.
ONE = {"cups": ("ml", 240), "cup": ("ml", 240), "pounds": ("g", 453.6), "lbs": ("g", 453.6), "lb": ("g", 453.6), "ounces": ("g", 28.35), "oz": ("g", 28.35),
       "pints": ("ml", 473), "quarts": ("ml", 946), "gallons": ("ml", 3785), "fl oz": ("ml", 29.57), "fluid ounces": ("ml", 29.57), "inches": ("cm", 2.54), "-inch": ("cm", 2.54)}
OPEN = [  # it is not certain what is meant, or it is no amount: no size at all
    "one and 1/2 cups milk", "one and a half cups milk", "1 cup and a half of milk", "1 cup and 1/2 of milk", "1 pound and a half", "2 plus 1/2 cups", "2 + 1/2 cups", "1/2 + 2 cups", "1/2 and 2 cups", "½/3/4 cups", "7 / 9 cups",
    "1 or 1/2 cup", "1 to 1/2 cup", "1 - 1/2 cup", "2 to 1 cups", "11/2 cups", "13/4 cups", "3/2 cups", "8/10 oz", "10/12 oz", "1/0 cup", "2 1/0 cups", "2 14/3 cups",
    "1,5 kg", "1,5 to 2 cups", "1.500 g", "1.500 ml", "2.250 g", "1.500 kg", "1 500 g flour", "12 000 g", "one or 2 cups", "two to 3 cups", "one - 2 cups", "350 and 1/2 cup milk",
    "1 - 8 oz package", "1-8 oz package", "1 – 8 oz block", "2-15 oz cans", "2 - 14.5 oz cans", "1-3 lb roast", "4-1-2 cups", "3-4-1/2 cups", "Step 1 - 2 cups flour", "step 2 1/2 cup",
    "Cut it in 2 and 1/2 cup of it", "the other 2 and 1/2 cup", "steps 1, 2 and 3 to 4 cups", "2 heaping cups", "1 scant cup", "1¹⁄₂ cups", "¹⁄₂ cup", "a cup or 2", "half a cup", "1 half cup",
    "one and a 1/2 cups", "1 and a scant 1/2 cups", "1and 1/2 cups", "oneand 1/2 cups", "1 an 1/2 cups", "1 adn 1/2 cups", "1 n 1/2 cups", "1,and 1/2 cups", "1, 1/2 cups", "one 1/2 cups", "Add 1. 5 cups flour", "1. 5 cups flour", "1, 5 cups flour",
    "beat 2 and a 1/2 cup of milk", "1 **and 1/2 cups** flour", "**1** and **1/2 cups**", "[1](https://a.example/b) 1/2 cups", "<b>1</b> <b>1/2 cups</b>", "*1* 1/2 cups", "1\u200b 1/2 cups", "2\n1/2 cups milk",
    "3 up to 4 cups", "from 4 up to 5 cups", "2 up to 3 pounds", "1 up to 1 1/2 cups", "3, up to 4 cups", "1,5 to about 2 cups", "3 or even 4 cups",
    # a bracket behind an amount that is not read says nothing about it
    "Add one and 1/2 cups (120 ml) flour.", "Add 1 plus 1/2 cups (120 ml)", "Add 2 - 1/2 cups (600 ml)", "Add 1 to 1/2 cup (360 ml)", "Stir in 1 - 8 oz (225 g) block.", "Add one and 1/2 cups (360 ml) milk.",
    "one and 1/2 cups/360 ml milk", "**1** cup (240 ml) milk", "two cups (480 ml) milk", "a scant cup (220 ml)", "3 up to 4 cups (960 ml)",
    "350°F to 375", "350°F - 375°", "350°F-180°C", "350 to 375", "350°", "8 oz-225 g", "1 and 2 and 1/2 cups", "between one and 2 cups", "2 &amp; 1/2 cups", "1&nbsp;1/2 cups", "1 &#8211; 2 cups", "2&frasl;3 cups", "**2** plus 1/2 cups", "1/2 1/4 cup"]
EXACT = [
    ("add **2 cups** milk and [1 cup](https://a.example/2) cream", "add **2 cups (480 ml)** milk and [1 cup (240 ml)](https://a.example/2) cream"), ("**2 cups** (480 ml) milk",) * 2, ("up to 4 cups", "up to 4 cups (960 ml)"),
    ("1 and a 1/2 cups milk", "1 and a 1/2 cups (360 ml) milk"), ("1 and a 1/2 pounds beef", "1 and a 1/2 pounds (680 g) beef"),
    ("1. 2 cups flour", "1. 2 cups (480 ml) flour"), ("⅓–9 cups", "⅓–9 cups (80-2160 ml)"), ("2 cans (400 g)", "2 cans (400 g / 14 oz)"), ("one 1/2-inch **thick** piece", "one 1/2-inch (1.3 cm) **thick** piece"),
    ("salt and 1/2 cup milk", "salt and 1/2 cup (120 ml) milk"), ("1 egg and 1/2 cup milk", "1 egg and 1/2 cup (120 ml) milk"),
    ("the dough from step 2 and 1/2 cup milk", "the dough from step 2 and 1/2 cup (120 ml) milk"), ("Steps 1 and 2 and 1/2 cup milk", "Steps 1 and 2 and 1/2 cup (120 ml) milk"),
    ("gas mark 4 and 1/2 cup milk", "gas mark 4 and 1/2 cup (120 ml) milk"), ("1 tablespoon and 1/2 cup milk", "1 tablespoon and 1/2 cup (120 ml) milk"),
    ("pour into 2 and 1/2 cups water", "pour into 2 and 1/2 cups (600 ml) water"), ("a heaping 1/2 cup", "a heaping 1/2 cup (120 ml)"), ("1 cup and 1/2 teaspoon salt", "1 cup (240 ml) and 1/2 teaspoon salt"),
    ("1. 1/2 cup milk", "1. 1/2 cup (120 ml) milk"), ("the eggs, 1/2 cup milk", "the eggs, 1/2 cup (120 ml) milk"), ("In step 1, 1/2 cup milk", "In step 1, 1/2 cup (120 ml) milk"),
    ("350°F-375°F", "350°F-375°F (175-190°C)"), ("350°F to 375°F", "350°F (175°C) to 375°F (190°C)"), ("350°F–375°F", "350°F (175°C)–375°F (190°C)"), ("350° to 375°F", "350° to 375°F (175-190°C)"),
    ("350°-375°F", "350°-375°F (175-190°C)"), ("350 degrees to 375 degrees F", "350 degrees to 375 degrees F (175-190°C)"), ("between 325 and 350°F", "between 325 and 350°F (165-175°C)"),
    ("135°F-140°F", "135°F-140°F (57-60°C)"), ("180°C-200°C", "180°C-200°C (350-390°F)"), ("350F-375F", "350F-375F (175-190°C)"), ("350°F (175°C) to 375°F (190°C)",) * 2,
    ("350°F or 30 minutes", "350°F (175°C) or 30 minutes"), ("at 350°F, 375°F for glass", "at 350°F (175°C), 375°F (190°C) for glass"),
    ("2 cups-3 cups", "2 cups-3 cups (480-720 ml)"), ("1 inch-2 inches", "1 inch-2 inches (2.5-5 cm)"), ("1 lb-1 1/2 lb", "1 lb-1 1/2 lb (455-680 g)"), ("900 g-1.35 kg", "900 g-1.35 kg (2-3 lb)"),
    ("9 and 1/2 x 13-inch", "9 and 1/2 x 13-inch (24x33 cm)"), ("9-1/2 x 13-inch", "9-1/2 x 13-inch (24x33 cm)"), ("9½×13 inch", "9½×13 inch (24x33 cm)"),
    ("8 1/2 x 4 1/2 x 2 1/2-inch", "8 1/2 x 4 1/2 x 2 1/2-inch (22x11x6 cm)"), ("8-1/2 by 4-1/2 inch", "8-1/2 by 4-1/2 inch (22x11 cm)"), ("a 9x13 pan",) * 2,
    ("2 14-ounce cans", "2 14-ounce (395 g) cans"), ("2 14 1/2-ounce cans", "2 14 1/2-ounce (410 g) cans"), ("2 (14 and 1/2 oz) cans", "2 (14 and 1/2 oz / 410 g) cans"), ("12-14 oz can", "12-14 oz (340-395 g) can"),
    ("1 400 g can", "1 400 g (14 oz) can"), ("1,500 g", "1,500 g (3.3 lb)"), ("0.125 oz", "0.125 oz (4 g)"), ("1.25 lb", "1.25 lb (565 g)"), ("1-2 lb roast", "1-2 lb (455-905 g) roast"),
    ("30 to 90 g (1-3 oz)",) * 2, ("2 1 1/2-inch steaks", "2 1 1/2-inch (3.8 cm) steaks"), ("one 1/2-inch piece", "one 1/2-inch (1.3 cm) piece"), ("a 1/2 cup", "a 1/2 cup (120 ml)"),
    ("2 and 1/2 cups (600 ml) milk",) * 2, ("1⁄2 cup (120 ml) milk",) * 2, ("1-1/2 to 2 cups (360-480 ml)",) * 2, ("1 cup plus 2 tablespoons", "1 cup (240 ml) plus 2 tablespoons"),
    ("2 tablespoons and 1/2 cup", "2 tablespoons and 1/2 cup (120 ml)"), ("1-1/2 lb./680 g beef",) * 2, ("Preheat to 350 and add 2 cups milk", "Preheat to 350 and add 2 cups (480 ml) milk")]
_TOKEN = re.compile(r"\d+|[½¼¾]|[^\W\d_]+|\S|\s+")


def second_reader(number: str) -> tuple | None:
    """(low, high) of a piece of text that is only a number: a small machine that eats it token by token. None: it can't be told."""
    tokens = [t.lower() for t in _TOKEN.findall(number.replace("⁄", "/").replace("–", "-"))]
    vulgar = {"½": F(1, 2), "¼": F(1, 4), "¾": F(3, 4)}

    def fraction(at: int):
        if tokens[at:at + 1] and tokens[at] in vulgar:
            return vulgar[tokens[at]], at + 1
        three = tokens[at:at + 3]
        if len(three) == 3 and three[0].isdigit() and three[1] == "/" and three[2].isdigit() and 0 < int(three[0]) < int(three[2]):
            return F(int(three[0]), int(three[2])), at + 3
        return None

    def one(at: int):
        if found := fraction(at):
            return found
        if not tokens[at:at + 1] or not tokens[at].isdigit():
            return None
        whole, at = int(tokens[at]), at + 1
        for join in ([" "], [], ["-"], [" ", "and", " "], [" ", "&", " "]):
            if tokens[at:at + len(join)] == join and (found := fraction(at + len(join))):
                return whole + found[0], found[1]
        return F(whole), at

    low = one(0)
    if not low:
        return None
    if low[1] == len(tokens):
        return low[0], low[0]
    rest = tokens[low[1]:]
    gap = next((g for g in ([" ", "to", " "], [" ", "or", " "], ["-"], [" ", "-", " "]) if rest[:len(g)] == g), None)
    high = one(low[1] + len(gap)) if gap else None
    return (low[0], high[0]) if high and high[1] == len(tokens) and high[0] > low[0] else None


class AmountTests(unittest.TestCase):
    def right(self, text, low, high, unit):
        """The size that was put behind it is that much, give or take the rounding of a kitchen."""
        new = add_other(text)
        found = re.fullmatch(re.escape(text.removesuffix(" of it")) + r" \(([\d.]+)(?:-([\d.]+))? (\w+)\) of it", new)
        self.assertTrue(found, new)
        name, much = ONE[unit]
        times = 1000 if found[3] in ("kg", "l") else 1
        self.assertEqual(found[3], {"kg": "kg", "l": "l"}.get(found[3], name), new)
        self.assertEqual(found[2] is None, low == high, new)
        for said, wanted in ((found[1], low), (found[2] or found[1], high)):
            self.assertLessEqual(abs(float(said) * times - wanted * much), max(0.045 * wanted * much, 0.51), new)

    def test_every_way_to_write_a_number_with_every_unit(self):
        self.assertGreater(len(WRITTEN) * len(ONE), 1000)
        for number, *what in WRITTEN:
            for unit in ONE:
                text = f"{number}{unit} of it" if unit[0] == "-" else f"{number} {unit} of it"
                with self.subTest(text):
                    self.right(text, what[0], what[-1], unit)

    def test_nothing_where_it_is_not_certain(self):
        for text in OPEN:
            with self.subTest(text):
                self.assertEqual(add_other(text), text)

    def test_what_stands_around_it(self):
        for text, want in EXACT:
            with self.subTest(text):
                self.assertEqual(add_other(text), want)
                self.assertEqual(add_other(want), want)

    def test_the_two_readers_never_say_something_else(self):
        chance = random.Random(24)
        bits = ("1", "2", "3", "10", "12", "1/2", "1/4", "3/4", "1⁄2", "½", "¾")
        joins = (" ", "", "-", "–", " - ", " and ", " & ", " to ", " or ", ", ", " x ", "/", ".", " plus ", " + ")
        read = 0
        for _ in range(6000):
            number = chance.choice(bits) + "".join(chance.choice(joins) + chance.choice(bits) for _ in range(chance.choice((0, 1, 1, 2, 2, 3))))
            text = f"{number} quarts"
            if (new := add_other(text)) == text or not (wanted := second_reader(number)):
                if new != text and re.match(r"\d+ \(|[^(]* x ", new) is None:  # it read only the end of it: then that has to stand on its own
                    self.assertRegex(number, r"(?:, | |\. ?)[^,]+$", new)
                    self.assertNotRegex(number, r"^[\d/½¾⁄]+(?:(?: to | or |-|–|/)[\d/½¾⁄]+|(?: and | & | \+ | plus )(?:\d+[/⁄]\d+|[½¾]))$", new)
                continue
            read += 1
            sizes = [float(x) for x in re.findall(r"[\d.]+", new[len(text):].strip(" ()").split(" ")[0])]
            unit = 1000 if new.endswith("l)") and not new.endswith("ml)") else 1
            for said, value in zip((sizes[0], sizes[-1]), wanted):
                self.assertLessEqual(abs(said * unit - float(value) * 946.353), max(0.03 * float(value) * 946.353, 26), new)
        self.assertGreater(read, 1000)

    def test_a_temperature_or_length_in_the_bracket_behind_an_amount(self):
        for text in ("Add 2 cups (110°F) water.", "Add 1 cup (2 inches) water.", "Heat 1 lb (145°F) beef"):
            self.assertEqual(add_other(text), text)

    def test_a_single_unit_behind_and(self):
        """"2 and 1/2 cup" is one number only where nothing in front of it can own the 2."""
        for front in ("", "Mix.\n", "- ", "(", "1. ", "Add ", "use ", "with ", "about ", "another ", "the remaining ", "plus ", "a "):
            self.assertIn("600 ml", add_other(f"{front}2 and 1/2 cup milk"), front)
        self.assertIn("(240-600 ml)", add_other("pour in 1 to 2 and 1/2 cup milk"))
        for front in ("Stir batch", "Pour bowl", "Combine mixture", "Take bag", "Heat burner", "Mix item", "Add group", "Fill jar", "Pour thermos", "Stir", "Fill each jar"):
            for text in (f"{front} 2 and 1/2 cup milk", f"{front} 2 & ½ cup milk", f"{front} 2 and 1/2 quart milk"):
                self.assertEqual(add_other(text), text)
        for text in ("Use rack 2 and 1/2 inch of water", "Stir batch 2 and 1/2 cups milk", "Grease pan 1 and 1/2 oz butter", "Fill bowls 1 and 2 and 1/2 cups milk", "Batch 1 - 2 cups flour"):
            self.assertEqual(add_other(text), text)
        for text, size in (("Fill each jar 2 and 1/2 cups", "600 ml"), ("Fill the pan 1 and 1/2 inches deep", "3.8 cm"), ("Pour 2 and 1/2 cups", "600 ml"), ("Stir 2 and 1/2 lb beef", "1.15 kg")):
            self.assertIn(f"({size})", add_other(text))

    def test_every_character_stays_in_its_place(self):
        for text in [x[0] for x in WRITTEN + EXACT] + OPEN:
            self.assertEqual(len(joined(text)), len(text))
        for text in ("2 and " * 20000, "1 and a " * 20000, "1 up to " * 20000, "**" * 20000, "[a](" * 20000, "<a " * 20000, "1. " * 20000, "between 1 " * 10000, "steps 1, " * 10000, "1 & 1/2 " * 5000):
            add_other(text)  # quick


class ElsewhereTests(unittest.TestCase):
    def test_a_wrong_bracket_of_an_older_build_is_put_right(self):
        """When the measurements of a recipe are made again, and only its own ones."""
        for text, wrong, right in (("Add 2 and 1/2 cups milk.", "(120 ml)", "(600 ml)"), ("Add 1⁄2 cup milk.", "(480 ml)", "(120 ml)")):
            old = re.sub(r"(cups?)", rf"\1 {wrong}", text)
            recipe = {"id": "r", "name": "x", "extras": {"mealieCompanionMeasure": "1 added"}, "recipeInstructions": [{"text": old}]}
            for known, want in ((Wrote(steps={_words(old): {wrong}}), re.sub(r"(cups?)", rf"\1 {right}", text)), (Wrote(), old)):
                todo = plan(recipe, MeasureSettings(steps=True), known)
                self.assertEqual(todo.changes.get("recipeInstructions", recipe["recipeInstructions"])[0]["text"], want)
                self.assertEqual(bool(todo.doubts), want == old)

    def test_a_bracket_for_only_a_part_of_the_amount(self):
        """Ours by the undo data: put right when the amount is read. Else someone has to look."""
        for text, wrong, right in (("Add 1-1/2 to 2 cups (480 ml) milk.", "(480 ml)", "(360-480 ml)"), ("Bake at 350-375°F (175°C).", "(175°C)", "(175-190°C)"),
                                   ("Add 1 and a 1/2 cups (120 ml) milk.", "(120 ml)", "(360 ml)"), ("Add one and 1/2 cups (120 ml) flour.", "(120 ml)", None),
                                   ("Add 1 **and 1/2 cups** (120 ml) flour.", "(120 ml)", None), ("Add 3 up to 4 cups (960 ml) milk.", "(960 ml)", None)):
            recipe = {"id": "r", "name": "x", "extras": {"mealieCompanionMeasure": "1 added"}, "recipeInstructions": [{"text": text}]}
            for known in (Wrote(steps={_words(text): {wrong}}), Wrote()):
                todo = plan(recipe, MeasureSettings(steps=True), known)
                fixed = right and known.steps
                self.assertEqual(todo.changes.get("recipeInstructions", recipe["recipeInstructions"])[0]["text"], text.replace(wrong, right) if fixed else text)
                self.assertEqual(len(todo.doubts), 0 if fixed else 1, text)
        for text in ("Add one and 1/2 cups (360 ml) milk.", "Stir in 1 - 8 oz (225 g) block.", "Add 1-1/2 to 2 cups (360-480 ml) milk."):
            self.assertEqual(plan({"id": "r", "recipeInstructions": [{"text": text}]}, MeasureSettings(steps=True)).doubts, [])

    def test_more_of_the_amount_in_the_note_of_a_line(self):
        cup, pound = {"name": "cup", "pluralName": "cups"}, {"name": "pound", "pluralName": "pounds"}
        for much, unit, note, stays in ((2, pound, "plus 4 ounces", True), (1, cup, "and 1/2 cups", True), (1, cup, "to 1 1/2 cups", True), (1, cup, "and a half", True), (1, cup, "chopped, plus 2 tablespoons", True),
                                        (1, cup, "plus more for the pan", False), (1, pound, "cut into 1/2-inch cubes", False), (1, pound, "1/2-inch cubes", False), (1, cup, "half and half", False)):
            line = {"quantity": much, "unit": unit, "food": {"name": "food"}, "note": note, "referenceId": "a"}
            todo = plan({"id": "r", "recipeIngredient": [line]}, MeasureSettings(lines="amount", note=True))
            self.assertEqual(todo.empty, stays, note)
        for note in ("plus 3 g salt", "or 500 g"):  # also with a size of the other system in it
            row = {**line, "note": f"{note} (240 ml)"}
            self.assertEqual(_line(row, MeasureSettings(lines="amount"), True, Wrote(lines={"a": {"(240 ml)"}}))["note"], note)
        old = {**line, "note": "and 1/2 cups (240 ml)"}  # written by an older build
        self.assertEqual(plan({"id": "r", "extras": {"mealieCompanionMeasure": "1 added"}, "recipeIngredient": [old]}, MeasureSettings(lines="amount"),
                              Wrote(lines={"a": {"(240 ml)"}})).changes["recipeIngredient"][0]["note"], "and 1/2 cups")

    def test_other_numbers_in_the_note_of_a_line(self):
        """They are not more of the amount: the line gets its size, and one of ours stays."""
        cup, pound = {"name": "cup", "pluralName": "cups"}, {"name": "pound", "pluralName": "pounds"}
        for unit, size, notes in ((pound, "(905 g)", (
                "cut into 1 to 2 inch cubes", "cut into 1-2 inch cubes", "sliced to 1/4 inch", "to 1 1/2-inch pieces", "to 2.5 cm thick", "cut to one-inch", "halved, 1 or 2 breasts",
                "or 2 breasts", "peeled and 2 set aside", "cut into 2 to 3 ounce pieces", "cut into 2-3 ounce pieces", "half and half", "plus a pinch")),
                (cup, "(480 ml)", ("cooled to 70°F", "warmed to 110 F", "cooled to 20 C", "from 2 and a half lemons"))):
            for note in notes:
                line = {"quantity": 2, "unit": unit, "food": {"name": "food"}, "note": note, "referenceId": "a"}
                new = _line(line, MeasureSettings(lines="amount"), False)
                self.assertEqual(new["note"], f"{note} {size}")
                again = plan({"id": "r", "extras": {"mealieCompanionMeasure": "1 added"}, "recipeIngredient": [new]}, MeasureSettings(lines="amount"), Wrote(lines={"a": {size}}))
                self.assertTrue(again.empty, note)
        for note in ("to 3", "up to 3, chopped", "- 3", "and 1/2", "& 1/2", "and 1/2 packed", "and half a cup", "or a cup", "plus 2 T", "minus 1 tbsp.", "plus 2 to 3 tablespoons", "plus 4&nbsp;ounces",
                     "**plus 4** ounces", "plus 1 more for dusting", "1/2 to 2 cups", "or 500 g"):
            line = {"quantity": 1, "unit": cup, "food": {"name": "food"}, "note": note}
            self.assertEqual(_line(line, MeasureSettings(lines="amount"), False), line, note)

    def test_no_size_of_ours_behind_an_amount_it_was_not_made_for(self):
        def again(was, now, note, piece, unit="pound", other=None):
            then, line = ({"quantity": q, "unit": {"name": u}, "food": {"name": "food"}, "note": f"{n} {piece}", "referenceId": "a"}
                          for q, u, n in ((was, unit, note), (now, other or unit, note)))
            return measure_again._line_again(then, line, {piece}, MeasureSettings(lines="amount"))[0]["note"]
        for was, now, note, piece, want in ((2, 2.25, "cut into 1 to 2 inch cubes", "(905 g)", "cut into 1 to 2 inch cubes (1 kg)"), (2, 2.25, "plus 4 ounces", "(905 g)", "plus 4 ounces"),
                                            (2, 1.9, "plus 4 ounces", "(905 g)", "plus 4 ounces"), (2, 3, "plus 4 ounces", "(905 g)", "plus 4 ounces"), (2, 2, "diced", "(905 g)", "diced (905 g)")):
            self.assertEqual(again(was, now, note, piece), want)
        self.assertEqual(again(4, 4.5, "warmed to 110°F", "(960 ml)", "cup"), "warmed to 110°F (1.1 l)")
        self.assertEqual(again(1, 14, "soft", "(240 ml)", "cup", "tablespoon"), "soft")  # 210 ml, and a spoon gets no size

    def test_an_amount_that_a_person_made_a_mixed_one(self):
        for was, now, piece, want in (("Add 2 cups (480 ml) milk.", "Add 2 and 1/2 cups (480 ml) milk.", "(480 ml)", "(600 ml)"), ("Add 2 and 1/2 cups (600 ml) milk.", "Add 3 cups (600 ml) milk.", "(600 ml)", "(720 ml)"),
                                      ("Add 2 cups (480 ml) milk.", "Add 2 to 3 cups (480 ml) milk.", "(480 ml)", "(480-720 ml)")):
            mine = measure_again.Known(steps={_words(was): {(x.says, x.piece) for x in behind(was, [piece])}}, last={"recipeInstructions": [{"text": was}]})
            todo = measure_again.plan({"id": "r", "extras": {"mealieCompanionMeasure": "1 added"}, "recipeInstructions": [{"text": now}]}, MeasureSettings(steps=True), mine)
            self.assertEqual(todo.changes["recipeInstructions"][0]["text"], now.replace(piece, want))

    def test_easy_copies_read_the_same(self):
        for text, key in (("2 and 1/2 cups milk", "2.5 cup"), ("2 & ½ cups milk", "2.5 cup"), ("1-1/2 to 2 cups milk", "1.5-2 cup"), ("1⁄2 cup milk", "0.5 cup"), ("step 2 and 1/2 cup milk", None)):
            rows = values(text)["amounts"]
            self.assertEqual([r.key for r in rows] if key else rows[-1].key, [key] if key else "0.5 cup")
            self.assertIn(rows[-1].said, text)
        self.assertTrue(mismatch("", "2 and 1/2 cups (120 ml)"))
        self.assertEqual(mismatch("", "2 and 1/2 cups (600 ml)"), "")
        self.assertEqual(values("Simmer 1 and 1/2 hours")["times"][0].key, (5400.0, 5400.0))

    def test_a_pair_saved_by_an_older_build_is_read_again(self):
        now = snap({"recipeInstructions": [{"text": "Add 2 and 1/2 cups milk."}], "recipeIngredient": []})
        old = {**now, "steps": [{**now["steps"][0], "uid": "u", "amounts": [["2", "2", ""], ["0.5 cup", "1/2 cups", ""]]}]}
        base = _upgraded({"v": 2, "original": old, "copy": old, "refs": {}})
        self.assertEqual((base["reads"], base["original"]["steps"][0]["uid"]), (READS, "u"))
        self.assertEqual(base["original"]["steps"][0]["amounts"], now["steps"][0]["amounts"])

    def test_an_amount_in_two_places_of_a_line(self):
        how = MeasureSettings(lines="amount")
        for note, stays in (("and 1/2 cups milk", True), ("1/2 cups milk", True), ("to 3 cups milk", True), ("- 3 cups milk", True), ("14 oz cans beans", False)):
            line = {"quantity": 2, "unit": None, "food": None, "note": note}
            self.assertEqual(_line(line, how, False) == line, stays, note)

    def test_servings(self):
        for text, want in (("Serves 1 1/2 people.", None), ("Serves 1½.", None), ("Serves 1 and 1/2.", None), ("Serves 1-1/2.", None), ("Serves 1⁄2.", None), ("Serves 1 to 1 1/2.", None),
                           ("Serves 2 and a half.", None), ("Serves 4 to 6.", 4), ("Serves 4.", 4), ("Serves 1 &amp; 1/2.", None), ("Serves 4, 1/2 cup each.", 4)):
            found = servings.stated({"description": text})
            self.assertEqual(found and found[0], want, text)


class SpokenTests(unittest.TestCase):
    def test_a_half_said_in_words(self):
        for text, want in (("Chill 1 and a half hours", 5400), ("Chill one and a half hours", 5400), ("Chill 1 hour and a half.", 5400), ("Chill an hour and a half", 5400),
                           ("Chill 2 & a half hours", 9000), ("Chill 1 and 1/2 hours", 5400)):
            self.assertEqual(len(spoken(text)), len(text))
            [row] = values(text)["times"]
            self.assertEqual((row.key, text[row.start:row.end]), ((want, want), text[6:].rstrip(".")))
        self.assertEqual([r.key for r in values("Add 2 and a half cups milk")["amounts"]], ["2.5 cup"])
        for text in ("Take the dough of step 2 and a half cup milk", "Add a cup and a half", "Rest 1 hour and a half cup milk", "Add milk and a half lemon"):
            self.assertEqual(spoken(text), joined(text))


M, H = 60, 3600
TIMES = {
    1.5 * H: ["1 and 1/2 hours", "1 & 1/2 hours", "1 and ½ hours", "1 and a 1/2 hours", "1 **and 1/2** hours", "<b>1</b> 1/2 hours", "1 1/2 hours", "1½ hours", "1 ½ hrs", "1-1/2 hours", "1–1/2 hours", "1 1⁄2 hours", "1.5 hours", "1-1/2 to 2 hours", "1 1/2-2 hours",
              "1½ to 2 hours", "1 and 1/2 to 2 hours", "an hour and a half", "one hour and a half", "1 hour and a half", "1 hour and one half", "1 hour and 1/2", "1h 30m", "1h30m", "1h30", "1h 30min", "1 hr 30 min",
              "1 hr. 30 min.", "1 hour 30 minutes", "1 hour and 30 minutes", "1 hour, 30 minutes", "1 hour & 30 minutes", "one and a half hours", "1 and a half hours", "one and one-half hours",
              "an hour and a half to 2 hours", "between 1 1/2 and 2 hours", "90 minutes", "ninety minutes"],
    2.5 * H: ["2 &amp; 1/2 hours", "2 and a half hours", "2 and 1/2 hours", "2 and ½ hours", "two and a half hours", "2 hours and a half", "2-1/2 hours", "2 1/2 to 3 hours", "2h 30m"],
    30 * M: ["half an hour", "half hour", "a half hour", "one half hour", "1/2 hour", "½ hour", "30 minutes", "30 min", "half an hour to 45 minutes", "1/2 to 3/4 hour"],
    45 * M: ["three quarters of an hour", "three-quarters of an hour", "3/4 of an hour", "3/4 hour", "¾ hour", "45 minutes to 1 hour", "45 min"],
    15 * M: ["a quarter of an hour", "quarter of an hour", "a quarter hour", "1/4 hour"], 1.25 * H: ["1 hour and a quarter", "1 and 1/4 hours", "1¼ hours", "1h 15m"],
    H: ["1 to 1-1/2 hours", "1 to 1 and 1/2 hours", "an hour to an hour and a half", "1 hour", "an hour", "1h", "one hour"], 2 * H: ["2 to 2 1/2 hours", "2-3 hours", "between 2 and 3 hours"],
    1.5 * M: ["1 and 1/2 minutes", "1-1/2 to 2 minutes", "a minute and a half", "1 minute 30 seconds"],
    None: ["1and 1/2 hours", "one and a 1/2 hours", "1 adn 1/2 hours", "1. 5 hours", "3 up to 4 hours", "1:30 hours", "1:30 minutes", "1.30 hours", "1 to 1/2 hour", "1 - 1/2 hours", "2 to 1 hours", "11/2 hours", "1 plus 1/2 hours", "1 hour plus 30 minutes", "1 hour, plus another 20 minutes",
           "1 hour plus overnight", "2 days and 3 hours", "1 hour 30", "1 hour and 45-60 minutes", "3 x 20 minutes", "2 × 10 minutes", "one to 2 and 1/2 hours and a half", "1,5 to 2,5 to 3 hours", "1-2-1/2 hours",
           "a few hours", "5 minutes/side", "350 - 30 minutes"]}


class TimeTests(unittest.TestCase):
    def test_every_way_to_write_a_time(self):
        for want, texts in TIMES.items():
            for text in texts:
                for around in ("Simmer for {}.", "Simmer {}, until tender.", "{}"):
                    with self.subTest(around.format(text)):
                        self.assertEqual(stated(around.format(text)), want)

    def test_a_single_hour_or_minute(self):
        for text, want in (("Bake 1 and 1/2 hour.", 5400), ("Fry each side 2 and 1/2 minutes.", 150), ("Cook the other side 1 and 1/2 minutes.", 90),
                           ("Bake tray 2 and 1/2 hour later turn it.", None), ("Fry side 1 and 1/2 minutes.", None), ("Rotate shelf 2 and 1/2 hour.", None)):
            self.assertEqual(stated(text), want, text)

    def test_not_the_number_of_a_step(self):
        self.assertEqual([stated(x) for x in ("Step 2 - 30 minutes", "Repeat step 2 and simmer 30 minutes")], [None, 1800])

    def test_the_words_around_still_count(self):
        for text in ("Stir every half hour.", "After an hour and a half, turn it.", "Chill for up to 2 and a half hours."):
            self.assertIsNone(stated(text), text)


if __name__ == "__main__":
    unittest.main()
