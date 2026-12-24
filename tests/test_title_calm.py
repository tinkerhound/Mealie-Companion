"""Names in capitals and odd names (TITLE_TIDY): the rules, and with the service and the fake Mealie."""

import dataclasses
import html
import io
import random
import unittest

from companion import commands, titles
from companion.config import Config
from companion.title_calm import calm_title
from companion.titles import new_title
from companion.writer import undo
from tests import test_titles, test_web_waiting

CAPITALS = [
    ("GRANDMA'S BEST BBQ RIBS", "Grandma's Best BBQ Ribs"),
    ("GRANDMA’S BEST BBQ RIBS", "Grandma’s Best BBQ Ribs"),
    ("chicken with rice", "Chicken with Rice"),
    ("pancakes", "Pancakes"),
    ("BROWNIES", "Brownies"),
    ("bbq ribs", "BBQ Ribs"),
    ("CHOCOLATE CHIP COOKIES II", "Chocolate Chip Cookies II"),
    ("MAC 'N' CHEESE BAKE", "Mac 'n' Cheese Bake"),
    ("MAC N CHEESE", "Mac n Cheese"),
    ("ROCK'N'ROLL SUSHI", "Rock'n'Roll Sushi"),
    ("PB&J PANCAKES", "PB&J Pancakes"),
    ("M&M'S COOKIES", "M&M's Cookies"),
    ("A&W ROOT BEER", "A&W Root Beer"),
    ("SLOW-COOKER PULLED PORK", "Slow-Cooker Pulled Pork"),
    ("MELT-IN-YOUR-MOUTH BRISKET", "Melt-in-Your-Mouth Brisket"),
    ("BONE-IN CHICKEN", "Bone-In Chicken"),
    ("T-BONE STEAK", "T-Bone Steak"),
    ("BAR-B-Q CHICKEN", "Bar-B-Q Chicken"),
    ("9X13 LASAGNA FOR 12", "9x13 Lasagna for 12"),
    ("30-MINUTE CHILI", "30-Minute Chili"),
    ("500G BEEF STEW", "500g Beef Stew"),
    ("500 G BEEF STEW", "500 g Beef Stew"),
    ("1.5 LB MEATLOAF", "1.5 lb Meatloaf"),
    ("GRANDMA´S STUFFING", "Grandma´s Stuffing"),
    ("350°F BAKED POTATOES", "350°F Baked Potatoes"),
    ("4TH OF JULY CAKE", "4th of July Cake"),
    ("CRÈME BRÛLÉE", "Crème Brûlée"),
    ("TARTE AUX POMMES", "Tarte aux Pommes"),
    ("CANARD À L'ORANGE", "Canard à l'Orange"),
    ("MOUSSE D'ABRICOT", "Mousse d'Abricot"),
    ("CHILI CON CARNE", "Chili con Carne"),
    ("JALAPEÑO POPPERS", "Jalapeño Poppers"),
    ("O'BRIEN POTATOES", "O'Brien Potatoes"),
    ("MCDONALD'S PANCAKES", "McDonald's Pancakes"),
    ("SOUP: THE BASICS", "Soup: The Basics"),
    ("COOKIES (THE GOOD ONES)", "Cookies (The Good Ones)"),
    ("STEAK VS. THE WORLD", "Steak vs. the World"),
    ("MRS. SMITH'S PIE", "Mrs. Smith's Pie"),
    ("PIE W/ CREAM", "Pie w/ Cream"),
    ("VITAMIN A SMOOTHIE", "Vitamin A Smoothie"),
    ("S'MORES BARS", "S'mores Bars"),
    ("BLTS WITH AVOCADO", "BLTs with Avocado"),
    ("#1 CHILI RECIPE", "#1 Chili Recipe"),
    ("GF BANANA BREAD 🍌", "GF Banana Bread 🍌"),
]
ODD = [
    ("Mac  and   Cheese", "Mac and Cheese"),
    ("Pancakes , Waffles", "Pancakes, Waffles"),
    ("Grandma's Pie !", "Grandma's Pie!"),
    ("- Pancakes -", "Pancakes"),
    ("Pancakes |", "Pancakes"),
    ("| Pancakes – ", "Pancakes"),
    ("Pancakes,", "Pancakes"),
    ("Mac &amp; Cheese", "Mac & Cheese"),
    ("Mac &amp;amp; Cheese", "Mac & Cheese"),
    ("Mom&#39;s Pie", "Mom's Pie"),
    ("Mom&#x2019;s&nbsp;Pie", "Mom’s Pie"),
    ("Cr&egrave;me Br&ucirc;l&eacute;e", "Crème Brûlée"),
    ("Best Pie Ever!!!", "Best Pie Ever!"),
    ("Pie??", "Pie?"),
    ("- (Vegan) Pie", "(Vegan) Pie"),
    ("GRANDMA&#39;S PIE &AMP; CREAM  -", "Grandma's Pie & Cream"),
]
STAYS = [
    # capitals that someone chose
    "BBQ Ribs", "iPhone Cake", "PB&J Bars", "Mac 'n' Cheese", "Chicken with rice", "EASY Pancakes", "Pie II", "McRib Copycat", "tarte Tatin",
    # may be an abbreviation
    "BLT", "PB&J", "BBQ", "KFC", "B.L.T.", "BLT DIP", "PIE", "XO", "V8",
    # not certain: German, Dutch, other rules or letters, unknown abbreviations, web addresses
    "APFELKUCHEN MIT SAHNE", "apfelkuchen mit sahne", "OMAS SCHNELLER APFELKUCHEN", "KÄSESPÄTZLE", "SÜSSE SUPPE", "GROSSE KARTOFFELSUPPE",
    "STAMPPOT MET WORST", "ŻUREK STAROPOLSKI", "БОРЩ УКРАИНСКИЙ", "麻婆豆腐", "PASTA E FAGIOLI", "LET US EAT CAKE", "ML CHICKEN BAKE", "XQZ CHICKEN BAKE",
    "LA GALBI RIBS", "WWW.EXAMPLE.COM PANCAKES", "chicken@home", "CR&FOO;ME PANCAKES", "DASH DIET CHICKEN", "B2B PANCAKES",
    # marks that belong there
    "Gâteau au chocolat !", "Quiche : la recette", "Wait ...", "Wait for it...", "What?!", "-18° Ice Cream", "Pie (Vegan)", "3 : 1 Ribs",
    "#1 Chili", "Cake :pizza:", "1/2 Pie", "Pie :)", "a &lt;b&gt; Pie", "&lt;", "Pie ½", "Mom's Pie – The Best", "Soup / Stew", "¡Tacos!",
    "Mac & Cheese", "AT&T; Cake", "---", "!!!", "", " ", "🍪", "12", "Crème bru\u0302le\u0301e",
]



class SecondRoundTests(unittest.TestCase):
    """What an independent tester found."""

    def test_these_change(self):
        for old, new in (("XI'AN NOODLES", "Xi'an Noodles"), ("PASTA ALL'AMATRICIANA", "Pasta all'Amatriciana"), ("GRADE A MAPLE SYRUP", "Grade A Maple Syrup"),
                         ("EVOO DRESSING", "EVOO Dressing"), ("ebay brownies", "eBay Brownies"), ("CHICKEN ALA KING", "Chicken ala King"), ("Fish &amp; Chips", "Fish & Chips"),
                         ("MY 'AS GOOD AS IT GETS' PIE", "My 'As Good as It Gets' Pie"), ("MAC 'N' CHEESE", "Mac 'n' Cheese"), ("Fish &#38; Chips", "Fish & Chips")):
            self.assertEqual(calm_title(old), new)
            self.assertEqual(calm_title(new), new)

    def test_these_stay(self):
        for name in ("Fish &notreal; Chips", "Say &copyright; Cake", "salt &amp pepper ribs", "SALT &AMP PEPPER RIBS", "AUNT VI'S ROLLS", "KAISERSCHMARRN WIE BEI OMA",
                     "DELUCA FAMILY MEATBALLS", "AUNT DEWITT'S PIE", "Cookies Grade A-", "-ish Cookies"):
            self.assertEqual(calm_title(name), name)


class CalmTitleTest(unittest.TestCase):
    def test_capitals_and_odd_leftovers(self):
        for old, new in CAPITALS + ODD:
            with self.subTest(old=old):
                self.assertEqual(calm_title(old), new)
                self.assertEqual(calm_title(new), new)

    def test_what_stays_exactly_as_it_is(self):
        self.assertGreaterEqual(len(STAYS), 25)
        for name in STAYS:
            with self.subTest(name=name):
                self.assertEqual(calm_title(name), name)

    def test_twice_is_once_and_no_word_is_lost(self):
        pieces = ("PIE CHICKEN BBQ THE OF pie chicken Cake 'N' N W/ A & - | , ! !!! : ( ) &amp; &#39;S &lt; ... LA MIT II 3 9X13 500 G É "
                  "L'ORANGE - MELT-IN-YOUR 🍪 \" ’ x").split() + ["  ", ""]
        random.seed(5)
        for n in range(6000):
            name = " ".join(random.choice(pieces) for _ in range(random.randint(1, 7)))
            for words in ("", "Pie, The"):
                config = _config(title_remove_words=words)
                new = new_title(name, config)
                with self.subTest(name=name, new=new, words=words):
                    self.assertEqual(new_title(new, config), new)
                    self.assertTrue(new.strip() or not name.strip())
                    if not words:
                        plain = [c for c in html.unescape(html.unescape(name)).casefold() if c.isalnum()]
                        self.assertEqual([c for c in html.unescape(new).casefold() if c.isalnum()], plain)

    def test_together_with_words_and_off_by_default(self):
        self.assertFalse(Config.title_tidy)
        both = _config(title_remove_words="Recipe, Easy")
        for old, new in (("EASY PANCAKES RECIPE!!!", "Pancakes!"), ("EASY BLT RECIPE", "BLT"), ("easy bbq ribs - recipe", "BBQ Ribs"),
                         ("Mac &amp; Cheese Recipe", "Mac & Cheese"), ("RECIPE", "Recipe"), ("Easy Pie", "Pie")):
            with self.subTest(old=old):
                self.assertEqual(new_title(old, both), new)
        self.assertEqual(new_title("EASY PANCAKES RECIPE!!!", dataclasses.replace(both, title_tidy=False)), "PANCAKES!!!")
        self.assertEqual(new_title("PANCAKES!!!", _config(title_tidy=False)), "PANCAKES!!!")
        for copy_ in ("BIG PANCAKES (Easy to follow)", "BIG PANCAKES (SIMPLE)"):
            self.assertEqual(new_title(copy_, _config(easy_name="(simple)")), copy_)

    def test_a_long_name(self):
        self.assertEqual(calm_title("PIE " * 200), "PIE " * 200)
        for name in (" -" * 249, "!, " * 160, "&amp;" * 99, "a" * 499, "A-" * 249):
            calm_title(name)


def _config(**changes):
    base = Config(mealie_url="http://mealie.test", token="x")
    return dataclasses.replace(base, **{"title_tidy": True, **changes})


class TidyLoop(test_titles.TitleTest):
    def setUp(self):
        super().setUp()
        self.config = dataclasses.replace(self.config, title_remove_words="", title_tidy=True)

    def test_ask_apply_undo_and_never_again(self):
        comp, slug = self.made("GRANDMA'S BEST BBQ RIBS")
        rid = self.fake.recipes[slug]["id"]
        [saved] = self.titles.waiting()
        self.assertEqual(saved["newName"], "Grandma's Best BBQ Ribs")
        self.assertEqual(self.fake.recipes[slug]["name"], "GRANDMA'S BEST BBQ RIBS")
        done = self.apply(comp, rid).recipe
        self.assertEqual((done["name"], done["slug"]), ("Grandma's Best BBQ Ribs", slug))  # same address
        undo(comp.client, self.snapshots, slug)
        self.assertEqual(self.live(comp, rid)["name"], "GRANDMA'S BEST BBQ RIBS")
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.settle(comp, 3)
        self.assertEqual(self.titles.waiting(), [])

    def test_words_and_capitals_are_one_suggestion(self):
        comp, slug = self.made("EASY PANCAKES RECIPE!!!", title_remove_words="Recipe, Easy")
        self.assertEqual([s["newName"] for s in self.titles.waiting()], ["Pancakes!"])
        self.assertEqual(comp.totals["titleSuggestions"], 1)

    def test_a_refused_one_is_not_asked_again(self):
        comp, slug = self.made("BIG PANCAKES")
        recipe = self.live(comp, slug)
        titles.reject(self.titles, recipe)
        comp.state.title_later(recipe["id"], recipe["name"])
        self.settle(comp, 2)
        self.assertEqual(self.titles.waiting(), [])

    def test_auto_dry_run_leave_alone_and_off(self):
        comp, slug = self.made("BIG PANCAKES", title_apply="auto")
        self.assertEqual((self.fake.recipes[slug]["name"], self.titles.waiting()), ("Big Pancakes", []))
        patches = self.fake.count("PATCH")
        self.settle(comp, 3)
        self.assertEqual(self.fake.count("PATCH"), patches)
        dry = self.companion(title_apply="auto", dry_run=True, data_dir=self.data / "dry")
        dry.cycle()
        self.recipe("BIG WAFFLES")
        self.settle(dry)
        self.assertEqual([s["newName"] for s in titles.TitleStore(self.data / "dry").waiting()], ["Big Waffles"])
        self.assertEqual((self.fake.count("PATCH"), self.fake.recipes["big-waffles"]["name"]), (patches, "BIG WAFFLES"))
        for n, changes in enumerate(({"title_tidy": False}, {"leave_alone_tag": "Hands off"})):
            comp = self.companion(title_apply="auto", data_dir=self.data / str(n), **changes)
            comp.cycle()
            made = self.fake.add_recipe(f"BIG CRUMPETS {n}")
            self.fake.recipes[made["slug"]]["tags"] = [self.fake.add_tag("Hands off")]
            self.settle(comp)
            self.assertEqual(self.fake.recipes[made["slug"]]["name"], f"BIG CRUMPETS {n}")
            self.assertEqual(titles.TitleStore(self.data / str(n)).waiting(), [])

    def test_commands(self):
        comp, out = self.companion(), io.StringIO()
        slug = self.recipe("BIG PANCAKES")
        self.recipe("Plain Bread")
        self.assertEqual(commands.titles_check_cmd(comp.config, None, out, comp.client), commands.OK)
        self.assertIn("BIG PANCAKES -> Big Pancakes", out.getvalue())
        self.assertIn("1 name would change", out.getvalue())
        self.assertEqual(commands.titles_apply_cmd(comp.config, "plain-bread", out, comp.client), commands.REFUSED)
        self.assertEqual(commands.titles_apply_cmd(comp.config, slug, out, comp.client), commands.OK)
        self.assertEqual(self.fake.recipes[slug]["name"], "Big Pancakes")
        off = dataclasses.replace(comp.config, title_tidy=False)
        self.assertEqual(commands.titles_check_cmd(off, None, out, comp.client), commands.REFUSED)


class TidyPage(test_web_waiting.WaitingTests):
    def test_the_card_speaks_of_a_new_address_only_when_there_is_one(self):
        b = self.start(ai=False, DRY_RUN="false")
        r = self.titles_wait("BIG PANCAKES", "Big Pancakes")
        self.assertNotIn("new web address", b.get("/waiting").text)
        self.assertIn("is now called Big Pancakes", self.click(b, "approve", "BIG PANCAKES"))
        self.assertEqual(self.live(r)["slug"], "big-pancakes")
        self.assertIn("Now: Big Pancakes", b.get("/history?kind=titles").text)
        page = b.get("/settings/clean-up").text
        self.assertIn("Fix names in capitals and odd names", page)
        self.assertIn('name="TITLE_TIDY"', page)


# the tests of the parents are not run a second time from here
for _cls in (TidyLoop, TidyPage):
    for _name in [n for n in dir(_cls) if n.startswith("test_") and n not in _cls.__dict__]:
        setattr(_cls, _name, None)


if __name__ == "__main__":
    unittest.main()
