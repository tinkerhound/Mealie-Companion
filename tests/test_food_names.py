"""New foods that Companion makes itself: no junk names, not too many, and no real food refused."""

import unittest
from datetime import timedelta

from companion.catalog import Catalog, normalize
from companion.food_names import why_not
from companion.lines import ACCEPTED, REJECTED, UNCHANGED, Pick, Rules, decide_line
from companion.mealie import MealieClient
from companion.new_foods import NewFoods
from companion.parse_feature import ParseSettings, process_recipe
from companion.preview import Changed, PreviewStore, do_for_real, entry_of, mark
from companion.report import describe
from companion.store import SnapshotStore
from tests.fake_mealie import TOKEN
from tests.test_lines import CUP, result, text_line
from tests.test_web import NOW, WebTest

REAL = """
all-purpose flour
bread flour
00 flour
almond flour
self-raising flour
cornstarch
baking powder
baking soda
bicarbonate of soda
cream of tartar
active dry yeast
instant dry yeast
fresh yeast
light brown sugar
dark brown sugar
powdered sugar
confectioners' sugar
demerara sugar
maple syrup
golden syrup
blackstrap molasses
raw honey
hot honey
vanilla extract
vanilla bean paste
semi-sweet chocolate chips
70% dark chocolate
unsweetened cocoa powder
hot chocolate mix
kosher salt
flaky sea salt
black peppercorns
crushed red pepper flakes
crushed red pepper
smoked paprika
hot smoked paprika
ground cumin
cumin seeds
coriander seeds
Chinese five-spice powder
five spice
seven-spice
za'atar
garam masala
herbes de Provence
bay leaves
curry leaves
kaffir lime leaves
dried bay leaf
dried oregano
dried cranberries
dried shiitake mushrooms
dry mustard
dry milk powder
dry ranch dressing mix
dry onion soup mix
cloves
clove
ground cloves
cinnamon stick
star anise
nutmeg
extra virgin olive oil
extra-virgin olive oil
cold-pressed rapeseed oil
toasted sesame oil
toasted sesame seeds
toasted coconut chips
vegetable oil
half and half
half-and-half
half & half
2% milk
two percent milk
M&M's
gram flour
half-fat crème fraîche
half fat milk
half-sour pickles
quarter pounders
pound cakes
bottle gourd
one-minute rice
two-minute noodles
hot red peppers
skinless salmon
organic milk
boneless ham
lightly salted peanuts
hot fudge sauce
1% low-fat milk
whole milk
buttermilk
heavy whipping cream
sour cream
crème fraîche
low-fat plain Greek yogurt
frozen yogurt
sweetened condensed milk
fat-free sweetened condensed milk
evaporated milk
unsweetened vanilla almond milk
unsalted butter
extra-sharp cheddar cheese
medium cheddar
small curd cottage cheese
large curd cottage cheese
fresh mozzarella
Parmigiano-Reggiano
pepper jack cheese
three cheese blend
four-cheese ravioli
shredded cheddar cheese
finely shredded Mexican cheese
shredded mozzarella
sweetened shredded coconut
unsweetened shredded coconut
shredded wheat
egg whites
large eggs
egg wash
firm tofu
extra-firm tofu
extra firm silken tofu
tempeh
ground beef
85% lean ground beef
extra lean ground beef
minced beef
lean minced lamb
beef mince
cubed steak
boneless skinless chicken thighs
rotisserie chicken
cooked ham
frozen cooked shrimp
smoked salmon
cold smoked salmon
oil-packed tuna
oil-packed sun-dried tomatoes
sun-dried tomatoes
anchovy fillets
hot Italian sausage
hot dogs
hot dog buns
cold cuts
prosciutto
corned beef
diced ham
diced tomatoes
petite diced tomatoes
fire-roasted diced tomatoes
no salt added diced tomatoes
crushed tomatoes
fire-roasted crushed tomatoes
crushed pineapple
whole peeled tomatoes
San Marzano tomatoes
tomato paste
canned chopped clams
chopped tomatoes
frozen chopped spinach
frozen peas
frozen puff pastry
frozen orange juice concentrate
frozen shredded hash browns
frozen corn kernels
frozen mixed berries
crushed ice
hot sauce
hot pepper sauce
hot water
warm water
soy sauce
low-sodium soy sauce
reduced-sodium chicken broth
fish sauce
Worcestershire sauce
sriracha
gochujang
sambal oelek
white miso
rice vinegar
apple cider vinegar
balsamic glaze
Dijon mustard
whole-grain mustard
mayonnaise
hot chili oil
medium grain rice
long-grain white rice
arborio rice
extra wide egg noodles
extra-long spaghetti
cup noodles
large flake oats
old-fashioned rolled oats
toasted wheat germ
panko
seasoned breadcrumbs
graham cracker crumbs
pound cake
ladyfingers
rye bread
sliced bread
seeded rye bread
Kalamata olives
sliced black olives
pitted dates
pitted green olives
blanched sliced almonds
slivered almonds
sliced almonds
pine nuts
crunchy peanut butter
extra crunchy peanut butter
tahini
chickpeas
black-eyed peas
dried black beans
instant mashed potatoes
sweet potatoes
Yukon Gold potatoes
baby bella mushrooms
Napa cabbage
bok choy
hot peppers
hot cherry peppers
hot banana peppers
jalapeño
butternut squash
hearts of palm
lemongrass
Granny Smith apples
ripe plantains
bananas
Meyer lemon
lemon zest
lime juice
orange blossom water
7UP
7 Up
ginger ale
dry white wine
dry sherry
Dr. Pepper
cold brew coffee
espresso powder
gluten-free all-purpose flour
1-to-1 gluten-free baking flour
pumpkin pie spice
everything bagel seasoning
taco seasoning
ready-to-use pie crust
store-bought pizza dough
gelatin leaves
vine leaves
leaf lard
green leaf lettuce
Boston lettuce
pork and beans
mac and cheese
salt and pepper
leg of lamb
rack of ribs
cream cheese
head cheese
Old Bay seasoning
Italian seasoning
extra fine sugar
extra dark rye flour
stick of butter
crème de cassis
farina per pizza
Brühwürfel
Süßkartoffeln
queso fresco
lait entier
pain de mie
""".strip().splitlines()

JUNK = """
dry ingredients
dried weight
frozen or canned
frozen is fine
dry well
dried and
crushed red
hot green
hot sauce to
the
to serve
juice of
onion and
INGREDIENTS
boneless
two-inch piece ginger
half onion
of flour
14 oz tomatoes
flour (sifted)
onion chopped
onion, chopped
chopped onions and peppers for garnish
cup
cups
tbsp
tablespoons
pinch
pinch salt
cloves garlic
clove of garlic
1/2 cup sugar
½ onion
salt to taste
water as needed until dough forms
mix the flour into the butter
crushed cookies
butter melted
melted butter
butter at room temperature
toasted walnuts
extra flour for dusting
about flour
dozen eggs
a little salt
a
x
flour*
for the sauce:
cooked rice leftovers
carrots peeled
large
chicken patted dry
divided
more sugar
package cream cheese
can tomatoes
oz
handful parsley
vegetable oil for frying
your favorite cheese
if desired parsley
one onion
sauce:
this is a really long line about how to do things
serving
optional
extra salt
hot cooked rice
grated
very cold butter
15 oz can
""".strip().splitlines()


def decide(name, rules=Rules(create_foods=True), conf=0.95):
    return decide_line(Pick(0, f"1 cup {name}"), text_line(f"1 cup {name}"), result(1, CUP, {"name": name}, food_conf=conf), Catalog([], [CUP]), rules)


class NameTests(unittest.TestCase):
    def test_a_real_food_is_never_refused(self):
        self.assertGreater(len(REAL), 150)
        self.assertEqual({name: why for name in REAL if (why := why_not(name)) and not decide(name).create_food}, {})
        refused = {name for name in REAL if not decide(name).create_food}
        self.assertEqual(refused, {"half and half", "half & half"})  # line_check takes these for two amounts, also without CREATE_FOODS

    def test_junk_keeps_its_amount_and_says_why(self):
        for name in JUNK:
            with self.subTest(name=name):
                self.assertTrue(why_not(name))
        for name in ("onion chopped", "crushed cookies", "flour for dusting", "14 oz tomatoes", "butter (melted)"):
            with self.subTest(name=name):
                d = decide(name)
                self.assertEqual((d.status, d.create_food, d.fallback_line, d.review), (ACCEPTED, None, None, False))
                self.assertEqual((d.line["quantity"], d.line["unit"]["name"], d.line["food"]), (1, "cup", None))
                self.assertIn(normalize(name), normalize(d.line["note"]))
                self.assertIn("does not look like the name of a food", d.no_food)
        d = decide_line(Pick(0, "crushed cookies"), text_line("crushed cookies"), result(0, None, {"name": "crushed cookies"}, food_conf=0.95), Catalog([], [CUP]), Rules(create_foods=True))
        self.assertEqual((d.status, d.review), (UNCHANGED, False))  # nothing to gain, as without CREATE_FOODS

    def test_only_when_it_would_make_a_food(self):
        for rules, conf, why in ((Rules(), 0.95, "making new foods is off"), (Rules(create_foods=True), 0.5, "not sure enough")):
            d = decide("crushed cookies", rules, conf)
            self.assertEqual((d.status, d.create_food, d.line["note"]), (ACCEPTED, None, "crushed cookies"))
            self.assertIn(why, d.no_food)

    def test_every_line_without_a_food_says_why(self):
        text = "1 tablespoon (2 g) dry lavender buds"
        spoon = {"id": "u-tbsp", "name": "tablespoon", "pluralName": "tablespoons", "abbreviation": "tbsp", "aliases": []}
        parsed = result(1, spoon, {"name": "dry lavender buds"}, note="2 g", food_conf=0.95)
        for rules, why in ((Rules(), "making new foods is off"), (Rules(create_foods=True), "“buds” in it, a part of a plant")):
            d = decide_line(Pick(0, text), text_line(text), parsed, Catalog([], [spoon]), rules)
            self.assertEqual((d.status, d.create_food, d.line["quantity"], d.line["food"]), (ACCEPTED, None, 1, None))
            self.assertIn("dry lavender buds", d.line["note"])
            self.assertIn(why, describe(d))
        d = decide_line(Pick(0, "lavender buds"), text_line("lavender buds"), result(0, None, {"name": "lavender buds"}, food_conf=0.95), Catalog([], []), Rules(create_foods=True))
        self.assertEqual(d.status, UNCHANGED)
        self.assertIn("“buds”", describe(d))


class LimitTests(WebTest):
    LINES = ["1 cup turnips", "2 cups turnips", "1 cup kale", "3 cups flour", "1 cup okra"]

    def setUp(self):
        super().setUp()
        self.fake.foods.clear()
        self.fake.units.clear()
        self.fake.add_unit("cup", "cups")
        self.fake.add_food("flour")
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0)
        self.store, self.time = SnapshotStore(self.data), NOW

    def recipe(self, name, lines=None):
        made = self.fake.add_recipe(name, lines or self.LINES)
        return self.client.get_recipe(made["slug"])

    def catalog(self):
        return Catalog(self.client.list_foods(), self.client.list_units())

    def parse(self, recipe, dry=False, **limits):
        return process_recipe(self.client, self.store, recipe, self.catalog(), ParseSettings(rules=Rules(create_foods=True, **limits), dry_run=dry), now=lambda: self.time)

    def test_one_recipe(self):
        recipe = self.recipe("Stew")
        dry = self.parse(recipe, dry=True, foods_per_recipe=2)
        self.assertEqual(len(self.fake.foods), 1)
        out = self.parse(recipe, foods_per_recipe=2)
        self.assertEqual([(d.status, d.reason) for d in dry.decisions], [(d.status, d.reason) for d in out.decisions])
        self.assertEqual([d.status for d in out.decisions], [ACCEPTED] * 4 + [REJECTED])
        self.assertIn("'okra' was not added to Mealie: the limit is 2 new foods in one recipe", out.decisions[4].reason)
        self.assertEqual(out.created_foods, ["kale", "turnips"])
        saved = self.fake.recipes["stew"]
        self.assertEqual(saved["recipeIngredient"][4], recipe["recipeIngredient"][4])
        self.assertEqual([t["name"] for t in saved["tags"]], ["Needs review"])

    def test_junk_in_a_recipe(self):
        recipe = self.recipe("Pie", ["2 cups crushed cookies", "1 cup kale"])
        dry = self.parse(recipe, dry=True)
        self.assertIn("“crushed” says how it is prepared", entry_of(recipe, dry, self.time)["lines"][0]["result"])
        out = self.parse(recipe)
        self.assertEqual((out.created_foods, out.review), (["kale"], False))
        line = self.fake.recipes["pie"]["recipeIngredient"][0]
        self.assertEqual((line["quantity"], line["unit"]["name"], line["food"], line["note"], line["originalText"]), (2, "cup", None, "crushed cookies", "2 cups crushed cookies"))
        self.assertEqual(self.fake.recipes["pie"]["tags"], [])  # nothing is wrong with the line

    def test_one_food_in_two_words_counts_once(self):
        out = self.parse(self.recipe("Stew", ["1 cup shallot", "1 cup shallots", "2 cups Shallot"]), foods_per_recipe=1)
        self.assertEqual(([d.status for d in out.decisions], out.created_foods, len(self.fake.foods)), ([ACCEPTED] * 3, ["shallot"], 2))

    def test_no_limit(self):
        self.assertEqual(len(self.parse(self.recipe("Stew"), foods_per_recipe=0, foods_per_day=0).created_foods), 3)

    def test_a_day(self):
        self.assertEqual(len(self.parse(self.recipe("Stew"), foods_per_day=4).created_foods), 3)
        out = self.parse(self.recipe("Soup", ["1 cup leeks", "1 cup okra", "1 cup beans"]), foods_per_day=4, foods_per_recipe=20)
        self.assertEqual(out.created_foods, ["leeks"])
        self.assertEqual(out.decisions[1].status, ACCEPTED)  # made for the stew
        self.assertIn("4 new foods in 24 hours", out.decisions[2].reason)
        self.time += timedelta(hours=25)
        self.assertEqual(self.parse(self.recipe("Salad", ["1 cup beans"]), foods_per_day=4).created_foods, ["beans"])

    def previewed(self, settings, recipe):
        dry = process_recipe(self.client, self.store, recipe, self.catalog(), ParseSettings(rules=settings.rules, dry_run=True), now=lambda: self.time)
        entry = entry_of(recipe, dry, self.time)
        PreviewStore(self.data).save(entry)
        return mark(entry)

    def test_leaving_a_line_out_makes_no_room_for_another(self):
        settings, recipe = ParseSettings(rules=Rules(create_foods=True, foods_per_recipe=1)), self.recipe("Soup", ["1 cup kale", "1 cup okra"])
        out = do_for_real(self.client, self.data, recipe["id"], self.previewed(settings, recipe), self.catalog(), settings, leave=frozenset({0}), now=lambda: self.time)
        self.assertEqual(out.created_foods, [])
        self.assertEqual(self.fake.recipes["soup"]["recipeIngredient"], recipe["recipeIngredient"])

    def test_more_or_less_room_than_the_person_saw_is_refused(self):
        settings, recipe = ParseSettings(rules=Rules(create_foods=True, foods_per_day=1)), self.recipe("Soup", ["1 cup kale"])
        seen = self.previewed(settings, recipe)
        NewFoods(self.data).add({"id": "x", "name": "x"}, recipe, self.time)
        with self.assertRaises(Changed):
            do_for_real(self.client, self.data, recipe["id"], seen, self.catalog(), settings, now=lambda: self.time)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST", "/api/foods"), 0)

    def test_the_day_can_not_end_between_looking_and_writing(self):
        settings, recipe = ParseSettings(rules=Rules(create_foods=True, foods_per_day=1)), self.recipe("Soup", ["1 cup kale", "1 cup flour"])
        NewFoods(self.data).add({"id": "x", "name": "x"}, recipe, NOW - timedelta(hours=24) + timedelta(seconds=1))
        seen, times = self.previewed(settings, recipe), iter([NOW])
        out = do_for_real(self.client, self.data, recipe["id"], seen, self.catalog(), settings, now=lambda: next(times, NOW + timedelta(minutes=1)))
        self.assertEqual(out.created_foods, [])

    def test_the_settings(self):
        self.connected(CREATE_FOODS="true", NEW_FOODS_PER_RECIPE="1", NEW_FOODS_PER_DAY="7")
        from companion.config import load_saved
        from companion.parse_feature import rules_of
        rules = rules_of(load_saved(self.data))
        self.assertEqual((rules.create_foods, rules.foods_per_recipe, rules.foods_per_day), (True, 1, 7))


if __name__ == "__main__":
    unittest.main()
