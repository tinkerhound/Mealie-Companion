"""Which names may be the same food or unit. The tables are the point: what is offered, and above all what never is."""

import itertools
import unittest

from companion.same_names import FOOD, UNIT, key, pairs, tidy, unit_of, why_pair, why_same, why_same_unit

NEVER = """baking soda|baking powder; butter|peanut butter; butter|buttermilk; peanut butter|buttermilk; cream|ice cream; cream|sour cream; ice cream|sour cream
egg|eggplant; egg|egg white; egg yolk|egg white; pepper|bell pepper; pepper|peppermint; pepper|peppers; corn|cornstarch; corn|cornmeal; flour|bread flour; flour|almond flour
all-purpose flour|bread flour; sugar|brown sugar; sugar|sugar snap peas; light brown sugar|dark brown sugar; salt|salted butter; coconut milk|coconut; coconut milk|coconut cream
vinegar|white wine vinegar; white wine vinegar|red wine vinegar; wine|vinegar; chicken|chicken stock; chicken stock|chicken broth; oil|olive oil; rice|rice vinegar; rice|rice wine
vanilla|vanilla sugar; vanilla extract|vanilla bean; ground beef|beef; dried basil|basil; dried basil|fresh basil; ground ginger|ginger; ginger|gingerbread
salted butter|unsalted butter; sweetened condensed milk|unsweetened condensed milk; condensed milk|evaporated milk; milk|milk powder; milk chocolate|chocolate milk
milk chocolate|dark chocolate; green|greens; green onion|onion; red onion|onion; sweet potato|potato; cocoa|coconut; cocoa|cacao; lemon|lemon juice; lime|lemon; lemon zest|lemon juice
tomato|tomato paste; tomato paste|tomato sauce; sun-dried tomato|dried tomato; clove|garlic clove; cinnamon stick|cinnamon; mint|mints; mustard|mustard seed; mustard|dry mustard
soy sauce|soy milk; fish|fish sauce; oats|oat milk; oat flour|oats; almond|almond milk; almond butter|butter; cheese|cream cheese; cream cheese|cream; cottage cheese|cheese
sweet bread|sweetbread; corn flour|cornflour; ground nuts|groundnuts; ground nut|groundnut; mince meat|mincemeat; white fish|whitefish; rose|rosé; pâtes|pâté; café|caffè
2% milk|1% milk; 2% milk|milk; 7-up|up; coffee|coffee grounds; coffee ground|coffee grounds; bitter|bitters; sweet|sweets; spirit|spirits; shell|shells; Ei|Eis; bass|bas; rice|ice
wheat|buckwheat; berry|berries mix; blackberry|black cherry; raspberry|strawberry; prawn|shrimp; cilantro|coriander; scallion|green onion; zucchini|courgette; whisky|whisk
boiling water|water; cold butter|butter; egg|egg noodles; noodle|egg noodles; leek|leak; bean|beans sprouts; bean sprouts|beans; pea|pear; pears|peas; plum|plump; date|dates syrup
half and half|half; tofu|silken tofu; 🥚|🍳; 7|8; -|egg; ...|egg; Öl|Ei; яйцо|яйца; <b>egg</b>|egg; ham|hamburger; ham|graham; thyme|time; turkey|turkey bacon; bacon|bacon bits
chili powder|chilli powder; chilli powders|chili powder; ladyfingers|lady finger; ladyfinger|lady fingers; corn starch|corn; corn starch|corn flour; cornflour|cornstarch; plain flour|all-purpose flour
caster sugar|superfine sugar; bicarbonate of soda|baking soda; double cream|heavy cream; aubergine|eggplant; rocket|arugula; mince|ground beef; single cream|light cream; icing sugar|powdered sugar
salt|kosher salt; salt|sea salt; salt|garlic salt; garlic|garlic powder; onion powder|onion; chili|chili powder; chili|chile; chili powder|curry powder; curry|curry paste
cayenne pepper|cayenne peppers; Cayenne Pepper|cayenne-peppers; white pepper|white peppers; black pepper|black peppers; lemon pepper|lemon peppers; hot pepper|hot peppers; red pepper|red peppers
ground pepper|ground peppers; orange bitter|orange bitters; peppermint|peppermints; spearmint|spearmints; after-dinner mint|after-dinner mints; mustard green|mustard greens; apple crisp|apple crisps
chips|chip; Chips|chip; crisps|crisp; grits|grit; corn grit|corn grits; Smarties|smarty; smartie|smarty; mixed spice|mixed spices; 5-spice powder|spice powder; 5 spice|7 spice
dripping|drippings; beef dripping|beef drippings; lady finger|lady's finger; lady fingers|lady’s fingers; ladyfingers|lady's fingers; lady finger|ladies' fingers
scotch whisky|irish whiskey; whisky|whisky sauce; bell pepper|pepper; bell peppers|peppers; chili pepper|chili; chili pepper|bell peppers"""

SAME = """lady's finger|lady’s fingers; Lady's Fingers|ladies' fingers; lady finger|lady fingers; egg|eggs; tomato|tomatoes; Butter|butter; crème fraîche|creme fraiche; olive  oil|olive oil; yogurt|yoghurt; all-purpose flour|all purpose flour; EGG|egg
potato|Potatoes; berry|berries; cherry|cherries; cookie|cookies; pie|pies; peach|peaches; radish|radishes; box|boxes; olive|olives; chive|chives; endive|endives; bay leaf|bay leaves
loaf|loaves; cheese|cheeses; quiche|quiches; brioche|brioches; kiwi|kiwis; zucchini|zucchinis; chili|chilis; chilli|chili; chillies|chilies; chilies|chili; mango|mangoes; mango|mangos
bell pepper|bell peppers; red onion|Red Onions; green bean|green beans; egg white|egg whites; heart of palm|hearts of palm; corn starch|cornstarch; ice berg|iceberg; half-and-half|half and half
salt & pepper|salt and pepper; confectioners' sugar|confectioner's sugar; confectioners sugar|confectioners’ sugar; purée|puree; jalapeño|jalapeno; jalapeño|jalapeños; jalapeños|jalapeno
pâté|pate; Gruyère|gruyere; piñata|pinata; smørrebrød|smorrebrod; extra-virgin olive oil|Extra Virgin Olive Oil; non-fat milk|nonfat milk; sun-dried tomatoes|sun dried tomato
vegetable stock|vegetables stock; doughnut|donut; omelette|omelet; ketchup|catsup; cinammon|cinnamon; brocolli|broccoli; Baker's yeast|bakers yeast; butter milk|buttermilk
oat meal|oatmeal; cous cous|couscous; Яйцо|яйцо; 🥚|🥚️; 2% milk|2% Milk; ﬁg|fig; egg |egg; egg,|egg; tofu|Tofu; soy-sauce|soy sauce; mayonaise|mayonnaise; yogourt|yoghurts
bell pepper|Bell-Peppers; red bell pepper|red bell peppers; chili pepper|chili peppers; chilli peppers|chili pepper; jalapeño pepper|jalapeno peppers; sweet pepper|sweet peppers; taco shell|taco shells
chocolate chip|chocolate chips; tortilla chips|tortilla chip; potato crisps|potato crisp; cookie|cooky; cookies|cooky; brownie|brownies; peppercorn|peppercorns
whisky|whiskey; whiskies|whiskeys; Irish whiskey|irish whisky; 5-spice powder|five spice powder; Chinese 5 spice|chinese five-spice; five-spice|5spice"""

UNITS_NEVER = """tsp|tbsp; T|t; teaspoon|tablespoon; oz|fl oz; ounce|fluid ounce; g|kg; gram|kilogram; g|G; mg|g; ml|l; milliliter|liter; cl|dl; cup|metric cup; pint|imperial pint
quart|pint; lb|oz; can|cup; can|c; package|packet; pinch|dash; bunch|branch; slice|clove; piece|slice; t|tablespoon; T|teaspoon; Tb|t; M|m; dash|dish; bag|box; gallon|gram; pt|pinch"""
UNITS_SAME = """tbsp|tablespoon; T|tablespoon; Tbsp.|tablespoons; TBSP|tbsp; t|teaspoon; tsp.|teaspoon; tsps|tsp; T|Tb; cup|cups; c|cup; C|cups; fl oz|fluid ounce; fl. oz.|fluid ounces
floz|fl oz; oz|ounces; lbs|pound; lb|lbs; g|gram; grams|gramme; kg|kilogram; Kg|kg; ml|milliliter; mL|millilitre; l|L; litre|liters; clove|cloves; bunch|bunches; Slice|slices; dash|dashes
leaf|leaves; pkg|package; pc|pieces; qt|quart; gal|gallons; pt|pints; doz|dozen; pinch|Pinch; table spoon|tablespoon; hand full|handful; handfull|handful; hand fulls|handfuls; C|c"""

# All of these are something else. None may be offered with any other.
APART = """almond;almond butter;almond extract;almond flour;almond milk;apple;apple cider;apple cider vinegar;apple juice;applesauce;apricot;arborio rice;artichoke;arugula;asparagus;avocado;avocado oil
bacon;baking powder;baking soda;balsamic vinegar;banana;barley;basil;bass;bay leaf;bean sprout;beef;beef broth;beef stock;beet;bell pepper;black bean;black pepper;blackberry;blue cheese;blueberry;bok choy
bread;bread flour;breadcrumb;broccoli;brown rice;brown sugar;brussels sprout;buckwheat;butter;buttermilk;butternut squash;cabbage;cake flour;canola oil;caper;caraway seed;cardamom;carrot;cashew;cauliflower
cayenne pepper;celery;celery salt;celery seed;cheddar cheese;cheese;cherry;cherry tomato;chicken;chicken breast;chicken broth;chicken stock;chicken thigh;chickpea;chili powder;chive;chocolate;chocolate chip
cilantro;cinnamon;clam;clove;cocoa butter;cocoa powder;coconut;coconut cream;coconut flour;coconut milk;coconut oil;coconut sugar;cod;coffee;coriander;corn;corn syrup;cornmeal;cornstarch;cottage cheese;couscous
crab;cranberry;cream;cream cheese;cream of tartar;cucumber;cumin;curry leaf;curry paste;curry powder;dark chocolate;date;dijon mustard;dill;dried basil;dried oregano;duck;egg;egg noodle;egg white;egg yolk
eggplant;evaporated milk;fennel;fennel seed;feta;fig;fish;fish sauce;flank steak;flour;garlic;garlic powder;garlic salt;ghee;ginger;goat;goat cheese;grape;grape tomato;grapefruit;green bean;green onion;greens
ground beef;ground ginger;ground pork;halibut;ham;hazelnut;heavy cream;honey;hot sauce;ice;ice cream;icing sugar;jalapeno;kale;ketchup;kidney bean;lamb;leek;lemon;lemon juice;lemon zest;lemongrass;lentil
lettuce;lime;lime juice;lobster;macadamia;mango;maple syrup;margarine;mayonnaise;milk;milk chocolate;mint;miso;molasses;mozzarella;mushroom;mussel;mustard;mustard seed;nectarine;noodle;nutmeg;oat;oat flour
oat milk;olive;olive oil;onion;onion powder;orange;orange juice;oregano;oyster;oyster sauce;panko;papaya;paprika;parmesan;parsley;parsnip;pasta;pea;peach;peanut;peanut butter;peanut oil;pear;pecan;pepper
peppermint;peppers;pickle;pine nut;pineapple;pistachio;plum;pork;pork belly;pork chop;potato;potato starch;powdered sugar;prawn;pumpkin;pumpkin seed;quinoa;radish;raisin;raspberry;red onion;red pepper flake
red wine;red wine vinegar;rhubarb;rice;rice flour;rice noodle;rice vinegar;rosemary;rum;rye;saffron;sage;salmon;salsa;salt;salted butter;sausage;scallion;scallop;sea salt;sesame oil;sesame seed;shallot;shrimp
smoked paprika;snow pea;sour cream;soy milk;soy sauce;spinach;squash;star anise;steak;strawberry;sugar;sunflower oil;sunflower seed;sweet corn;sweet potato;tahini;tapioca;tarragon;tea;thyme;tofu;tomato
tomato paste;tomato puree;tomato sauce;tortilla;tuna;turkey;turmeric;turnip;unsalted butter;vanilla;vanilla bean;vanilla extract;vanilla sugar;veal;vegetable broth;vegetable oil;vinegar;walnut;water;watercress
watermelon;wheat;white chocolate;white onion;white pepper;white rice;white wine;white wine vinegar;whole milk;whole wheat flour;yeast;yellow onion;yogurt;zucchini"""


def rows(table):
    return [tuple(x.split("|")) for x in table.replace("\n", ";").split(";") if "|" in x]


def food(name, n=0, **more):
    return {"id": f"{name}-{n}", "name": name, "pluralName": None, "aliases": [], **more}


class NameTests(unittest.TestCase):
    def each(self, table, same, expected):
        for a, b in rows(table):
            for x, y in ((a, b), (b, a)):
                with self.subTest(a=x, b=y):
                    self.assertEqual(bool(same(x, y)), expected, same(x, y))

    def test_never_offered(self):
        self.assertGreater(len(rows(NEVER)), 120)
        self.each(NEVER, why_same, False)

    def test_offered(self):
        self.assertGreater(len(rows(SAME)), 70)
        self.each(SAME, why_same, True)
        for a, b in rows(SAME):
            self.assertEqual(key(a), key(b), (a, b))  # else pairs() would not find it

    def test_units(self):
        self.each(UNITS_NEVER, why_same_unit, False)
        self.each(UNITS_SAME, why_same_unit, True)

    def test_in_a_whole_list_nothing_else_is_offered(self):
        names = [n for n in APART.replace("\n", ";").split(";") if n]
        self.assertGreater(len(names), 280)
        self.assertEqual([(a["name"], b["name"]) for a, b, _ in pairs(FOOD, map(food, names))], [])
        doubled = [food(n, k) for k, make in enumerate((str, str.upper)) for n in map(make, names)]
        found = pairs(FOOD, doubled)
        self.assertEqual(len(found), len(names))
        self.assertTrue(all(a["name"].upper() == b["name"] for a, b, _ in found))

    def test_the_reason_is_in_words(self):
        for a, b, why in (("Egg", "egg", "capitals"), ("purée", "puree", "accents"), ("all-purpose flour", "all purpose flour", "hyphens"), ("egg", "eggs", "plural"),
                          ("yogurt", "yoghurt", "spellings"), ("corn starch", "cornstarch", "spaces between")):
            self.assertIn(why, why_same(a, b))
        self.assertIn("tablespoon", why_same_unit("tbsp", "T"))

    def test_empty_and_strange_names(self):
        for a in ("", "   ", None, "\u200b", ",", "\u200d"):
            for b in ("", " ", None, "egg", "\u200b"):
                self.assertEqual(why_same(a, b), "")
                self.assertEqual(why_same_unit(a, b), "")
        long = "very " * 2000 + "egg"
        self.assertTrue(why_same(long, long + "s"))
        self.assertEqual(tidy("a\n b\t"), "a b")
        self.assertEqual(pairs(FOOD, [food("", 1), food("", 2), food(" ", 3)]), [])
        self.assertTrue(why_same("<script>egg</script>", "<SCRIPT>egg</script>"))

    def test_plural_and_alias_in_mealie(self):
        scallion, onion = food("scallion"), food("green onion", aliases=[{"name": "Scallions"}])
        self.assertIn("already an alias", why_pair(FOOD, scallion, onion))
        self.assertEqual(why_pair(FOOD, scallion, onion), why_pair(FOOD, onion, scallion))
        self.assertIn("plural that Mealie has", why_pair(FOOD, food("oxen"), food("ox", pluralName="oxen")))
        self.assertEqual(why_pair(FOOD, food("peppers"), food("pepper", pluralName="peppers")), "")  # the spice and the vegetable, whatever Mealie says
        self.assertEqual(why_pair(FOOD, food("Cayenne-Peppers"), food("cayenne pepper", pluralName="cayenne peppers")), "")
        self.assertIn("plural", why_pair(FOOD, food("bell peppers"), food("bell pepper", pluralName="bell peppers")))
        both = [food(n, aliases=[{"name": "green"}]) for n in ("kale", "chard")]
        self.assertEqual(why_pair(FOOD, *both), "")  # only an alias in common says nothing
        self.assertEqual(len(pairs(FOOD, [scallion, onion, food("ox", pluralName="oxen"), food("oxen")])), 2)

    def test_units_with_sizes_and_abbreviations(self):
        def unit(name, quantity=None, standard=None, **more):
            return food(name, abbreviation="", pluralAbbreviation="", standardQuantity=quantity, standardUnit=standard, **more)
        self.assertEqual(why_pair(UNIT, unit("cup", 240, "milliliter"), unit("cups", 250, "milliliter")), "")
        self.assertTrue(why_pair(UNIT, unit("cup", 240, "milliliter"), unit("cups", 240.0, "milliliter")))
        self.assertTrue(why_pair(UNIT, unit("cup", 240, "milliliter"), unit("cups")))
        can, cup = {**unit("can"), "abbreviation": "c"}, {**unit("cup"), "abbreviation": "c"}
        self.assertEqual(why_pair(UNIT, can, cup), "")
        self.assertEqual(why_pair(UNIT, can, unit("c")), "")  # c is a cup
        self.assertEqual(why_pair(UNIT, unit("tsp"), unit("tablespoon", aliases=[{"name": "tsp"}])), "")  # a wrong alias proves nothing
        self.assertIn("abbreviation", why_pair(UNIT, {**unit("envelope"), "abbreviation": "env"}, unit("env")))
        self.assertEqual(len(pairs(UNIT, [unit("tbsp"), unit("tablespoon"), unit("t"), unit("T"), can, cup])), 3)

    def test_a_big_list_is_quick(self):
        found = pairs(FOOD, [food(f"thing {a}{b}{c}", n) for n, (a, b, c) in enumerate(itertools.product("abcdefghijklmnop", repeat=3))])
        self.assertEqual(found, [])

    def test_unit_of(self):
        self.assertEqual([unit_of(x) for x in ("T", "t", "Tbsp.", "cups", "bunch", "FL. OZ")], ["tablespoon", "teaspoon", "tablespoon", "cup", "", "fluid ounce"])


if __name__ == "__main__":
    unittest.main()
