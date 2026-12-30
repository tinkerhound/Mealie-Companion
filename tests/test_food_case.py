"""FOOD_NAMES: how the name of a new food is written. Only capitals may change."""

import random
import unittest

from companion.catalog import Catalog
from companion.food_case import _COMMON, _KNOWN, _key, ALL_LOWER, AS_WRITTEN, LOWER, SENTENCE, TITLE, UPPER, styled
from companion.config import save_changes
from companion.lines import ACCEPTED, Pick, Rules, decide_line, limit_new_foods
from companion.options import BY_KEY, FOOD_STYLES, MY_FOOD_NAMES_MAX, check
from tests import test_preview
from tests.test_lines import CUP, food, result, text_line
from tests.test_web import WebTest


class StyleTests(unittest.TestCase):
    def check(self, style, *pairs):
        for name, want in pairs:
            with self.subTest(style=style, name=name):
                self.assertEqual(styled(name, style), want)

    def test_small_letters_but_names_keep_their_capital(self):
        self.check(LOWER, ("Olive Oil", "olive oil"), ("olive oil", "olive oil"), ("OLIVE OIL", "olive oil"), ("Black Pepper", "black pepper"), ("Butter", "butter"),
                   ("Greek Yogurt", "Greek yogurt"), ("greek yogurt", "Greek yogurt"), ("GREEK YOGURT", "Greek yogurt"), ("greek-style yogurt", "Greek-style yogurt"),
                   ("dijon mustard", "Dijon mustard"), ("monterey jack cheese", "Monterey Jack cheese"), ("Jack fruit", "jack fruit"), ("brussels sprouts", "Brussels sprouts"),
                   ("gruyere", "Gruyere"), ("GRUYÈRE", "Gruyère"), ("gruye\u0300re", "Gruye\u0300re"), ("Cheddar", "cheddar"), ("Brie", "brie"), ("Turkey", "turkey"),
                   ("oreos", "Oreos"), ("granny smith apples", "Granny Smith apples"), ("hershey’s syrup", "Hershey’s syrup"), ("m&m's", "M&M's"), ("French Fries", "french fries"), ("french bread", "French bread"),
                   ("Polish sausage", "Polish sausage"), ("serrano ham", "Serrano ham"), ("Serrano Pepper", "serrano pepper"), ("buffalo mozzarella", "buffalo mozzarella"), ("buffalo wings", "Buffalo wings"))

    def test_a_capital_that_is_not_in_the_list(self):
        self.check(LOWER, ("smoked Fage", "smoked Fage"), ("Smoked Fage", "smoked fage"), ("Fage yogurt", "fage yogurt"), ("mccormick chili", "McCormick chili"), ("SunButter", "SunButter"),
                   ("Creamy SunButter", "creamy SunButter"), ("bbq sauce", "BBQ sauce"), ("BBQ SAUCE", "BBQ sauce"), ("7up", "7UP"), ("msg", "MSG"), ("Vitamin C powder", "vitamin C powder"), ("XYZ gum", "XYZ gum"),
                   ("Salt and Pepper", "salt and pepper"), ("smoked Gouda", "smoked gouda"))

    def test_single_letters_with_a_dot_or_hyphen(self):
        self.check(LOWER, ("X.O. sauce", "X.O. sauce"), ("X.O. Sauce", "X.O. sauce"), ("xo sauce", "XO sauce"), ("A.1.", "A.1."), ("A.1. Steak Sauce", "A.1. steak sauce"), ("T-bone", "T-bone"), ("T-Bone Steak", "T-bone steak"), ("t-bone steaks", "T-bone steaks"),
                   ("T-BONE STEAK", "T-bone steak"), ("B.B.Q. SAUCE", "B.B.Q. sauce"), ("U-bone", "U-bone"), ("A Good Oil", "a good oil"))

    def test_the_pepper_and_the_brand(self):
        for word in ("chili", "chile", "chilli", "pepper", "chilies", "chillies", "chiles", "peppers"):
            self.check(LOWER, (f"Bird's Eye {word.title()}", f"bird's eye {word}"), (f"Thai Bird’s Eye {word}", f"Thai bird’s eye {word}"))
            self.check(SENTENCE, (f"bird's eye {word}", f"Bird's eye {word}"))
        self.check(LOWER, ("birds eye peas", "Birds Eye peas"))
        self.check(SENTENCE, ("birds eye peas", "Birds Eye peas"))

    def test_more_names(self):
        self.check(LOWER, *((x.lower(), x) for x in ("Ritz crackers", "Bramley apple", "Calabrian chili", "Maris Piper potatoes", "Jersey Royal potatoes", "Cumberland sausage", "Yorkshire pudding", "Lotus Biscoff spread", "herbes de Provence",
                                                     "piment d'Espelette", "Shaoxing wine", "McIntosh apple", "Monterey Jack", "Swiss cheese", "Parmesan", "Roquefort", "Gruyère", "Georgian wine")), ("Lotus Root", "lotus root"))
        self.check(TITLE, ("herbes de provence", "Herbes de Provence"), ("piment d’espelette", "Piment d’Espelette"))
        self.check(SENTENCE, ("herbes de provence", "Herbes de Provence"))
        for cheese in "asiago brie camembert cheddar colby cotija edam feta fontina gorgonzola gouda havarti manchego mozzarella provolone".split():
            self.check(LOWER, (cheese.title(), cheese), (f"smoked {cheese.title()}", f"smoked {cheese}"))

    def test_a_word_behind_an_apostrophe(self):
        self.check(LOWER, ("Olio d'Oliva", "olio d'oliva"), ("olio d'Oliva", "olio d'oliva"), ("Huile D’Olive", "huile d’olive"), ("OLIO D'OLIVA", "olio d'oliva"), ("L'Huile d'Olive", "l'huile d'olive"), ("Spaghetti all'Uovo", "spaghetti all'uovo"), ("huile d'olive Zorba", "huile d'olive Zorba"),
                   ("Piment d'Espelette", "piment d'Espelette"), ("Piment d’Espelette", "piment d’Espelette"), ("Land O'Lakes", "Land O'Lakes"), ("land o'lakes butter", "Land O'Lakes butter"), ("Jambon d'Auvergne", "jambon d'Auvergne"), ("D'Artagnan duck", "D'Artagnan duck"))
        self.check(TITLE, ("huile d'olive", "Huile d'Olive"), ("HUILE D’OLIVE", "Huile d’Olive"), ("l'aglio", "L'Aglio"), ("L'Ail Noir", "L'Ail Noir"), ("d'Olive oil", "D'Olive Oil"))
        self.check(SENTENCE, ("Huile d'Olive Vierge", "Huile d'olive vierge"), ("huile d'olive Zorba", "Huile d'olive Zorba"))

    def test_my_own_names(self):
        own = "Fage, Club House, iSi, van Zorb, JACK, Olive, KIRMIZI, Mac & Zorba"
        for name, *want in (("fage yogurt", "Fage yogurt", "Fage yogurt", "Fage Yogurt", "Fage yogurt", "Fage YOGURT"), ("SMOKED FAGE", "smoked Fage", "smoked Fage", "Smoked Fage", "Smoked Fage", "SMOKED Fage"),
                            ("club house spice", "Club House spice", "Club House spice", "Club House Spice", "Club House spice", "Club House SPICE"), ("House club", "house club", "house club", "House Club", "House club", "HOUSE CLUB"),
                            ("ISI cream", "iSi cream", "iSi cream", "iSi Cream", "iSi cream", "iSi CREAM"), ("Van Zorb jam", "van Zorb jam", "van Zorb jam", "van Zorb Jam", "van Zorb jam", "van Zorb JAM"),
                            ("monterey jack", "Monterey JACK", "monterey JACK", "Monterey JACK", "Monterey JACK", "MONTEREY JACK"),  # before the list
                            ("OLIVE oil", "Olive oil", "Olive oil", "Olive Oil", "Olive oil", "Olive OIL"),  # and before the common words
                            ("fagel", "fagel", "fagel", "Fagel", "Fagel", "FAGEL"), ("fages", "Fages", "Fages", "Fages", "Fages", "Fages"), ("mac & zorba", "Mac & Zorba", "Mac & Zorba", "Mac & Zorba", "Mac & Zorba", "Mac & Zorba"),
                            ("Weißwurst fage", "weißwurst Fage", "weißwurst Fage", "Weißwurst Fage", "Weißwurst Fage", "Weißwurst Fage")):
            for style, new in zip((LOWER, ALL_LOWER, TITLE, SENTENCE, UPPER), want):
                with self.subTest(style=style, name=name):
                    self.assertEqual(styled(name, style, own), new)
        self.assertEqual(styled("FAGE yogurt", AS_WRITTEN, own), "FAGE yogurt")
        self.assertEqual(styled("fage yogurt", LOWER), "fage yogurt")

    def test_my_own_name_with_a_sharp_s(self):
        for own, name, want in (("GroßHans Brot", "großhans brot", "GroßHans Brot"), ("MaßKrug", "MASSKRUG", "MassKrug")):
            self.assertEqual(styled(name, LOWER, own), want)

    def test_what_may_be_typed_as_own_names(self):
        o = BY_KEY["MY_FOOD_NAMES"]
        for raw, want in (("", ""), (" , ,", ""), ("Fage", "Fage"), (" Fage ,, Club   House,Fage", "Fage, Club House"), ("Land O’Lakes, 7Up, M&M's, Côte d'Or", "Land O’Lakes, 7Up, M&M's, Côte d'Or"), ("ÜLKER, 日本", "ÜLKER, 日本")):
            self.assertEqual((check(o, raw), check(o, want)), (want, want))
        for raw, why in (("x" * 61, "longer than 60"), ("Fage\nClub", "one line"), ("Fa\x07ge", "can't be read"), ("Fa\u202ege", "can't be read"), ("Fage, FAGE", "both 'Fage' and 'FAGE'"), ("Fagé, Fage", "both"),
                         ("&", "no letters"), ("12", "no letters"), ("Mac/Zorba", "can't be used"), ("Mac (Zorba)", "can't be used"), (", ".join(f"Name{n}x" for n in range(MY_FOOD_NAMES_MAX + 1)), "at most 200")):
            with self.subTest(raw=raw[:20]), self.assertRaisesRegex(ValueError, why):
                check(o, raw)

    def test_names_that_were_missing(self):
        self.check(LOWER, *((x.lower(), x) for x in ("Snickers bars", "Skittles", "Twix", "Rolos", "Ferrero Rocher", "Milky Way bars", "Mars bars", "Saskatoon berries", "Nanaimo bars", "Quebec maple syrup",
                                                     "Quaker oats", "Chobani yogurt", "Robin Hood flour")), ("Snickers Bar", "Snickers bar"), ("Québec", "Québec"), ("Bar", "bar"))
        self.check(LOWER, *((x, x.lower()) for x in ("Russian dressing", "Russian Dressing", "RUSSIAN DRESSING", "russian dressing", "creamy Russian dressing", "rye from Russia")))  # small on purpose
        self.check(SENTENCE, ("chopped snickers", "Chopped Snickers"))

    def test_common_words_are_never_a_brand(self):
        self.check(LOWER, ("chicken Breast", "chicken breast"), ("smoked Paprika", "smoked paprika"), ("cherry Tomatoes", "cherry tomatoes"), ("dried Berries", "dried berries"), ("bay Leaves", "bay leaves"), ("crème Fraîche", "crème fraîche"), ("smoked Fage Yogurt", "smoked Fage yogurt"))
        self.check(SENTENCE, ("Smoked fage Chicken Zorble", "Smoked fage chicken Zorble"))
        self.assertFalse({_key(w) for p in _KNOWN.values() if len(p) == 1 for w in p} & _COMMON)

    def test_the_other_styles(self):
        self.check(TITLE, ("olive oil", "Olive Oil"), ("OLIVE OIL", "Olive Oil"), ("cream of tartar", "Cream of Tartar"), ("half-and-half", "Half-and-Half"), ("the works", "The Works"), ("key lime", "Key Lime"),
                   ("french fries", "French Fries"), ("mccormick bbq rub", "McCormick BBQ Rub"), ("jalapeño", "Jalapeño"), ("2% milk", "2% Milk"))
        self.check(SENTENCE, ("olive oil", "Olive oil"), ("Olive Oil", "Olive oil"), ("smoked greek yogurt", "Smoked Greek yogurt"), ("french fries", "French fries"), ("SunButter", "SunButter"), ("crème fraîche", "Crème fraîche"))
        self.check(ALL_LOWER, ("Greek Yogurt", "greek yogurt"), ("MSG", "msg"), ("CRÈME", "crème"))
        self.check(UPPER, ("Greek yogurt", "GREEK YOGURT"), ("jalapeño", "JALAPEÑO"), ("Weißwurst", "Weißwurst"))
        for name, *want in (("za'atar", "za'atar", "Za'atar", "Za'atar", "ZA'ATAR"), ("Dutch-Process Cocoa", "Dutch-process cocoa", "Dutch-Process Cocoa", "Dutch-process cocoa", "DUTCH-PROCESS COCOA"),
                            ("Half-and-Half", "half-and-half", "Half-and-Half", "Half-and-half", "HALF-AND-HALF"), ("confectioners' sugar", "confectioners' sugar", "Confectioners' Sugar", "Confectioners' sugar", "CONFECTIONERS' SUGAR"),
                            ("bird's eye chili", "bird's eye chili", "Bird's Eye Chili", "Bird's eye chili", "BIRD'S EYE CHILI"), ("Œufs", "œufs", "Œufs", "Œufs", "ŒUFS"), ("Éclair", "éclair", "Éclair", "Éclair", "ÉCLAIR"),
                            ("süße Sahne", "süße Sahne", "Süße Sahne", "Süße sahne", "süße Sahne"), ("İzmir Köfte", "İzmir köfte", "İzmir Köfte", "İzmir köfte", "İZMIR KÖFTE"), ("Olivenöl", "olivenöl", "Olivenöl", "Olivenöl", "OLIVENÖL")):
            for style, new in zip((LOWER, TITLE, SENTENCE, UPPER), want):
                self.check(style, (name, new))
        self.check(AS_WRITTEN, ("oLIVE Oil", "oLIVE Oil"))

    def test_nothing_but_capitals_changes_and_twice_is_once(self):
        rnd = random.Random(188)
        words = ["olive", "Oil", "OIL", "MSG", "a", "A", "C", "of", "And", "McX", "dE", "ß", "ẞx", "İstanbul", "ı", "ǅ", "ﬁg", "ΣΑΣ", "ς", "e\u0301", "ÉCLAIR", "'s", "½", "7", ".", "T-", "X.", "Paprika", "7Up", "K", "ſ", "ŉ", "_", "日本", "\u0301", "’", "d'Olive", "D’OLIVA", "l'Zorba", "d'", "", "Ꭰ", "ꭰ",
                 *(rnd.choice((str.lower, str.upper, str.title, str))(" ".join(p)) for p in _KNOWN.values())]
        own = check(BY_KEY["MY_FOOD_NAMES"], "OLIVE, oil, mCx, Paprika a, D'olive, İstanbul, ẞx, ΣΑΣ, ǅ, a A C, T-of, éclair, B, 7uP, Jack")
        letters = "aAbBzZéÉßİıǅǆſKς ΣΩώ'’-.&_ \t½7\u0301\u0345ﬁŉ日"
        for _ in range(15000):
            name = "".join(rnd.choice(words) + rnd.choice((" ", " ", "-", " & ", ", ", "")) for _ in range(rnd.randint(1, 5))) if rnd.random() < 0.7 else "".join(rnd.choices(letters, k=rnd.randint(0, 12)))
            for style in FOOD_STYLES:
                new = styled(name, style)
                self.assertEqual((new.casefold(), len(new)), (name.casefold(), len(name)), (name, style))
                self.assertEqual(styled(new, style), new, (name, style))
                new = styled(name, style, own)
                self.assertEqual((new.casefold(), len(new)), (name.casefold(), len(name)), (name, style))
                self.assertEqual(styled(new, style, own), new, (name, style))


class LineTests(unittest.TestCase):
    def decide(self, name, style=LOWER, foods=(), index=0):
        text = f"1 cup {name}"
        return decide_line(Pick(index, text), text_line(text), result(1, CUP, {"id": None, "name": name}), Catalog(foods, [CUP]), Rules(create_foods=True, food_names=style))

    def test_a_new_food_gets_the_style(self):
        for style, want in ((LOWER, "olive oil"), (TITLE, "Olive Oil"), (SENTENCE, "Olive oil"), (UPPER, "OLIVE OIL"), (AS_WRITTEN, "Olive Oil")):
            d = self.decide("Olive Oil", style)
            self.assertEqual((d.status, d.create_food, d.reason), (ACCEPTED, want, f"new food {want!r} will be created"))
        self.assertEqual(self.decide("Olive Oil").fallback_line["note"], "Olive Oil")  # what stays text is as the recipe has it

    def test_a_new_food_gets_my_own_name(self):
        text = "1 cup smoked fage"
        d = decide_line(Pick(0, text), text_line(text), result(1, CUP, {"id": None, "name": "smoked fage"}), Catalog((), [CUP]), Rules(create_foods=True, food_names=LOWER, my_food_names="Fage"))
        self.assertEqual(d.create_food, "smoked Fage")

    def test_a_food_that_is_there_stays_as_it_is(self):
        there = food("OLIVE Oil")
        d = self.decide("olive oil", foods=[there])
        self.assertEqual((d.create_food, d.line["food"]), (None, there))

    def test_two_spellings_count_once(self):
        some = [self.decide(name, index=n) for n, name in enumerate(("Olive Oil", "olive oil", "smoked Fage", "smoked fage"))]
        out = limit_new_foods(some, Catalog([], []), Rules(create_foods=True, foods_per_recipe=2), 0)
        self.assertEqual([d.status for d in out], [ACCEPTED] * 4)


class DryRunTests(WebTest):
    start, recipe, button, press = (vars(test_preview.DryRunPageTests)[k] for k in ("start", "recipe", "button", "press"))

    def test_what_the_page_shows_is_what_is_made(self):
        b = self.start(CREATE_FOODS="true")
        self.recipe(lines=["2 cups flour", "1 cup Greek Zorbles", "2 cups greek zorbles"])
        self.loop.cycle()
        page = b.get("/dry-run").text
        self.assertIn("Greek zorbles (new food)", page)
        self.assertNotIn("Greek Zorbles (new food)", page)
        button = self.button(page)
        save_changes(self.data, {"FOOD_NAMES": "title"})
        page = self.press(b, do="real", **button)
        self.assertIn("the result would be different now", page)
        self.assertEqual(len(self.fake.foods), 1)
        self.press(b, do="real", **self.button(page))
        self.assertEqual([f["name"] for f in self.fake.foods], ["flour", "Greek Zorbles"])


if __name__ == "__main__":
    unittest.main()
