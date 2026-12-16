"""Diet tags (Gluten Free, Dairy Free, Vegetarian, Vegan, Alcohol Free), checked against the recipe.

Someone may eat by these tags, so a missing tag is fine and a wrong one is not. The AI picks
them; this module takes one back when an ingredient or a step names something that does not fit,
or something that often doesn't (broth, sausage, oats, a mix). No list of wrong foods is ever
complete, so every word of an ingredient must also be known: a food that fits, an amount, or a
plain description ("chopped"). One unknown word (a brand, "corn dogs", another language) and the
tag is left off. A "... Free" tag it knows
no words for, such as Nut Free, is never added.

It reads words, not labels: a plain-looking product can still contain something. The tag is a
help for searching, never a promise for someone with an allergy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .cleanup_feature import ingredient_line
from .tagsettings import TagSettings, name_key


@dataclass(frozen=True)
class Diet:
    name: str
    said: str  # text that says this is already the right kind ("gluten free flour")
    fine: str  # names that only look wrong ("coconut milk")
    wrong: str  # does not fit, or often doesn't
    known: str  # foods that fit; an ingredient line without one is unknown
    dishes: str = ""  # wrong too, but also the dish being made or a common verb: in a step only
    #                   after with / over / on


def _words(text: str) -> str:
    return "|".join(re.escape(w.strip()) for w in text.replace("\n", " ").split(",") if w.strip())


_PANS = r"(?:bread|cake|muffin|cookie|pie|biscuit|pizza|pasta) (?:pan|tin|sheet|cutter|dish|plate|stone|pot|knife)"

_MEAT = _words("""meat, beef, steak, veal, pork, ham, bacon, pancetta, prosciutto, salami, pepperoni, chorizo,
    sausage, bratwurst, kielbasa, hot dog, wiener, frankfurter, lamb, mutton, goat, venison, bison, moose, rabbit,
    chicken, turkey, duck, goose, hen, poultry, liver, meatball, hamburger, brisket, sirloin, rib, chuck,
    fish, salmon, tuna, cod, halibut, tilapia, trout, pickerel, haddock, sardine, anchovy, anchovies, shrimp, prawn,
    crab, lobster, scallop, clam, mussel, oyster, squid, calamari, seafood, worcestershire,
    caesar dressing, lard, suet, tallow, schmaltz, drippings, gelatin, gelatine, jello, jell o, marshmallow,
    broth, stock, bouillon, consomme, gravy, andouille, pastrami, bologna, mortadella, capicola, soppressata, jerky,
    elk, guanciale, lardon, peameal, burger, snapper, mahi, bass, catfish, swordfish, walleye, flounder, mackerel,
    herring, lox, crayfish, octopus, eel, caviar, bonito, dashi, nam pla, demi glace, gummy, gummies, kimchi,
    can chili, can of chili, refried beans, baked beans, jelly bean, candy, sweetbread, tripe, escargot, spam, nduja""")
_CUTS = _words("""roast, tenderloin, loin, flank, shank, drumstick, thigh, breast, cutlet, mince, ground round, wing,
    kidney, perch, sole, char, roe, speck, brat, smokies, fillet, filet""")
_DAIRY = _words("""milk, buttermilk, milkshake, butter, buttered, buttery, ghee, cream, creamer, creme, crème,
    cheese, cheddar, mozzarella, parmesan, parmigiano, romano, pecorino, ricotta, feta, gouda, brie, gruyere, gruyère,
    provolone, mascarpone, monterey jack, pepper jack, velveeta, queso, paneer, halloumi, yogurt, yoghurt, kefir,
    custard, whey, casein, curd, quark, gelato, whipped topping, cool whip, dulce de leche,
    caramel, toffee, fudge, nutella, chocolate, margarine, ranch, alfredo, bechamel, béchamel,
    pesto, oreo, pudding, frosting, icing, parm, asiago, swiss, colby, fontina, manchego, burrata, bocconcini,
    havarti, boursin, gorgonzola, roquefort, stilton, camembert, cotija, muenster, cheez, butterscotch, butter cup,
    protein powder, half & half, eggnog, sherbet, tzatziki, labneh, skyr, baileys, hollandaise, mashed potato,
    vodka sauce, cheeto, garlic bread, creamy, creamed, scalloped, cadbury""")

# Foods known to fit, by kind. Plain foods only: nothing that comes as a mix or a ready product.
_PLANTS = _words("""wine vinegar, sherry vinegar, champagne vinegar, soy milk, soy, cassava, maple, oyster mushroom,
    beefsteak tomato, coconut milk, coconut cream, almond milk, pepper flake,
    coconut flake, simple syrup, mixed berries, mixed nuts, sugar, salt, pepper, peppercorn, water, ice, oil, vinegar, shortening, syrup, molasses, agave,
    vanilla, baking soda, baking powder, bicarbonate, yeast, cornstarch, corn starch, arrowroot, tapioca, xanthan gum,
    cream of tartar, cocoa, cacao, coffee, espresso, tea, juice, zest, lemonade, soda, club soda, tonic, ginger ale,
    ginger beer, root beer, food coloring, food colouring, pectin, agar, nutritional yeast, tamari, coconut aminos,
    liquid smoke, mustard, ketchup, salsa, hot sauce, tabasco, sriracha, tomato sauce, tomato paste, passata,
    applesauce, apple sauce, jam, jelly, marmalade, apple cider, sweet cider, cider vinegar, hummus, tahini,
    basil, oregano, thyme, rosemary, sage, parsley, cilantro, coriander, dill, mint, tarragon, chive, chervil,
    marjoram, bay leaf, bay leaves, lavender, cinnamon, nutmeg, clove, allspice, cardamom, ginger, turmeric, cumin,
    paprika, cayenne, chili, chilli, chile, chilies, chiles, fennel, anise, caraway, saffron, sumac, curry powder,
    lemongrass, mustard seed, sesame, poppy seed, celery seed, herb, spice, horseradish, wasabi,
    onion, shallot, leek, scallion, garlic, potato, yam, carrot, celery, celeriac, parsnip, turnip, rutabaga, beet,
    radish, tomato, tomatillo, cucumber, pickle, zucchini, squash, pumpkin, eggplant, bell pepper, jalapeno, jalapeño,
    poblano, serrano, chipotle, spinach, kale, chard, arugula, lettuce, cabbage, bok choy, brussels sprout, sprout,
    broccoli, cauliflower, asparagus, artichoke, green beans, pea, corn, okra, mushroom, cremini, portobello,
    shiitake, olive, caper, avocado, rhubarb, seaweed, nori, bean, lentil, chickpea, edamame, tofu, tempeh,
    apple, banana, orange, lemon, lime, grapefruit, clementine, mandarin, grape, raisin, currant, cherry, cherries,
    peach, peaches, nectarine, plum, prune, apricot, pear, mango, mangoes, pineapple, papaya, kiwi, melon,
    cantaloupe, watermelon, honeydew, fig, date, pomegranate, passion fruit, coconut, fruit,
    almond, walnut, pecan, cashew, pistachio, hazelnut, macadamia, peanut, pine nut, nut, sunflower seed,
    pumpkin seed, pepita, chia, flax, flaxseed, hemp heart, seed,
    rice, quinoa, polenta, cornmeal, masa harina, millet, buckwheat, amaranth""") + r"|\w*berry|\w*berries"
# Words around a food that say nothing about what is in it.
_PLAIN_WORDS = frozenset("""a an the of for to in into at from with and or plus about approximately optional more less extra additional
    each per if needed desired taste your favorite favourite such as total divided
    cup c teaspoon tsp t tablespoon tbsp tbs tb ounce oz fluid fl pound lb lbs gram g gr kilogram kg milliliter millilitre ml
    liter litre l dl cl quart qt pint pt gallon inch cm mm pinch dash handful splash drizzle drop sprinkle dollop knob
    can jar bottle box bag package pkg packet container carton tub tin stick block bunch head sprig stalk
    rib ear slice piece chunk wedge strip half halves third quarter cube leaf leaves bud stem floret kernel
    half one two three four five six seven eight nine ten eleven twelve dozen couple few several some
    small medium large big jumbo mini thin thick thinly thickly whole heaping scant level packed lightly firmly
    fresh freshly frozen thawed dried dry raw ripe overripe cooked uncooked canned drained rinsed washed peeled unpeeled
    seeded pitted cored trimmed chopped diced minced sliced grated shredded crushed crumbled ground cracked mashed
    pureed puréed puree purée melted softened chilled cold warm hot boiling lukewarm cool room temperature
    beaten separated sifted toasted roasted roughly coarsely finely coarse fine very juiced squeezed zested
    halved quartered cubed julienned torn bite size sized pure natural organic plain regular unsweetened sweetened
    sweet bitter salted unsalted low reduced sodium fat nonfat free full light lite lean skim virgin refined unrefined
    white black red green yellow purple golden brown dark pink blue orange baby english russet yukon gold roma
    granulated superfine powdered icing confectioners confectioner caster castor demerara turbo cane kosher sea table
    flaky himalayan active instant quick rapid rise distilled filtered sparkling mineral carbonated neutral
    vegetable canola sunflower safflower olive avocado cooking baking powder extract essence flavoring flavouring
    long short medium grain basmati jasmine arborio wild vine ripened fire smoked hungarian italian thai persian
    key meyer granny smith gala honeycrisp navel pinto navy kidney cannellini garbanzo lima butter butternut spaghetti
    acorn boneless skinless skin bone lean stewing garnish garnishing serving greasing rolling dusting topping
    silken firm soft tart flat curly stone new old fashioned rolled all purpose unbleached bleached enriched
    cut up off removed discarded reserved only part parts tender heart hearts
    no salt added stir smooth crunchy creamy chunky wheel zest juice flower petal concentrate strong weak brewed steel""".split())
_WHEAT = _words("""gluten free flour blend, gluten free flour, flour, wheat, barley, farro, bulgur, couscous, semolina, oat, oatmeal, bread, breadcrumb, panko, bun,
    pita, tortilla, baguette, sourdough, pasta, noodle, spaghetti, macaroni, penne, rigatoni, rotini, fusilli,
    linguine, lasagna, orzo, soy sauce, soya sauce, vegetable broth, vegetable stock""")
_EGGS = _words("egg, yolk, egg white, honey, mayonnaise, mayo")
_PLAIN_DAIRY = _words("""milk, buttermilk, butter, ghee, cream, cheese, cheddar, mozzarella, parmesan, ricotta, feta,
    gouda, brie, provolone, mascarpone, yogurt, yoghurt, kefir""")
_PLAIN_MEAT = _words("""beef, steak, veal, pork, ham, bacon, prosciutto, pancetta, lamb, venison, bison, chicken, turkey,
    duck, fish, salmon, tuna, cod, halibut, tilapia, trout, haddock, shrimp, prawn, lobster, scallop, clam, mussel,
    anchovy, anchovies, lard, gelatin, gelatine""")
_VEG_FINE = (r"(?:vegetable|veggie|mushroom) (?:broth|stock|bouillon|consomme|gravy)|stock ?pot|"
             r"(?:coconut|jackfruit|tomato|mushroom) meat|oyster mushroom|(?:celery|lettuce|rhubarb) rib|"
             r"ribs? (?:of )?(?:celery|rhubarb)|ribs removed|in stock|kidney bean|"
             r"hamburger bun|hot dog bun|beef ?steak tomato(?:e)?|(?:cauliflower|portobello) steak")
_DAIRY_FINE = (r"(?:almond|coconut|oat|soy|soya|rice|cashew|hemp|macadamia|nut) (?:milk|cream|yogurt|yoghurt|butter)|"
               r"(?:peanut|cocoa|cacao|shea|apple|sunflower|sunflower seed|seed|pumpkin) butter(?! cup)|"
               r"cream of (?:tartar|coconut|wheat|rice)|creamed coconut|icing sugar|"
               r"butter (?:lettuce|bean)|cream soda|cream together|bean curd")

DIETS: tuple[Diet, ...] = (
    Diet("Gluten Free", r"gluten free",
         fine=(r"(?:almond|coconut|rice|corn|chickpea|garbanzo|tapioca|potato|buckwheat|sorghum|cassava|teff|millet|"
               r"quinoa|soy|masa|arrowroot|hazelnut|banana|lentil|plantain|amaranth) "
               r"(?:flour|noodle|pasta|cracker|vermicelli)|"
               r"(?:zucchini|shirataki|glass|kelp|konjac|rice stick|cellophane) noodle|"
               r"corn tortilla|tortilla chip|spaghetti squash|(?:ginger|root|birch) beer|ginger ale|"
               r"stock ?pot|in stock|cream of (?:tartar|coconut|rice)|trail mix|sour mix"),
         wrong=_words("""flour, floured, all purpose flour, whole wheat flour, bread flour, cake flour, self rising flour,
             wheat, rye, barley, spelt, farro, kamut, triticale, semolina, durum, bulgur, couscous, seitan,
             malt, malted, beer, ale, lager, stout, oat, oatmeal, granola, muesli, cereal, bran,
             panko, crouton, matzo, matzoh, breaded, breading, breadcrumb, stuffing,
             soy sauce, teriyaki, hoisin, oyster sauce, worcestershire, miso, broth, stock, bouillon, gravy, roux,
             sausage, meatball, imitation crab, licorice, oreo, graham, all purpose, mac, freekeh, emmer, einkorn,
             krispies, rice a roni, flakes cereal, cornflake, corn flake, grape nuts, cheerio, saltine, biscoff,
             speculoos, digestive, bisquick, tempura, shake and bake, soya sauce, shoyu, ponzu, ovaltine, guinness,
             brewer's yeast, matzah, tabbouleh, burger, beyond meat, fried onion, potsticker, farina, lo mein,
             chow mein, taco shell, garlic bread, baked beans, fish stick,
             fish finger, chicken strip, chicken finger, nugget, can chili, can of chili, surimi, marinade, barbecue sauce, bbq sauce, chow, batter mix""")
         + r"|cream of \w+|condensed \w+",
         known=f"{_PLANTS}|{_EGGS}|{_PLAIN_DAIRY}|{_PLAIN_MEAT}|{_CUTS}",
         dishes=_words("""bread, bun, roll, baguette, bagel, ciabatta, focaccia, sourdough, brioche, pita, naan, tortilla,
             wrap, toast, biscuit, cracker, pretzel, wafer, cookie, cake, brownie, muffin, pie, crust, pastry, phyllo,
             filo, dough, pizza, waffle, pancake, croissant, doughnut, donut, ladyfinger, dumpling, wonton, gyoza, mix,
             pasta, noodle, lasagna, lasagne, spaghetti, macaroni, penne, rigatoni, rotini, fusilli, farfalle,
             fettuccine, linguine, tagliatelle, vermicelli, orzo, gnocchi, ravioli, tortellini, perogy, perogies,
             pierogi, ramen, udon, soba, dressing, seasoning, soup, gingersnap, shortbread, sponge, ziti, bucatini,
             cavatappi, angel hair, shell, elbow, bow tie, ditalini, manicotti, cannelloni, pappardelle, cone, batter,
             crumb""")),
    Diet("Dairy Free", r"dairy free|non dairy|vegan|plant based", fine=_DAIRY_FINE, wrong=_DAIRY,
         known=f"{_PLANTS}|{_WHEAT}|{_EGGS}|{_PLAIN_MEAT}|{_CUTS}",
         dishes=_words("soup, dressing, seasoning mix, cookie, cake mix, brownie mix, pancake mix, biscuit, croissant, brioche, pastry")),
    Diet("Vegetarian", r"vegetarian|vegan|meatless|meat free|plant based", fine=rf"{_VEG_FINE}|goats? (?:cheese|milk)", wrong=_MEAT,
         known=f"{_PLANTS}|{_WHEAT}|{_EGGS}|{_PLAIN_DAIRY}|chocolate", dishes=rf"{_CUTS}|soup"),
    Diet("Vegan", r"vegan|plant based",
         fine=rf"{_VEG_FINE}|{_DAIRY_FINE}|(?:flax|chia) egg|egg replacer",
         wrong=rf"{_MEAT}|{_DAIRY}|" + _words(
             "egg, yolk, meringue, mayonnaise, mayo, aioli, honey, miracle whip, tartar sauce, royal jelly, bee pollen, "
             "fresh pasta"),
         known=f"{_PLANTS}|{_WHEAT}",
         dishes=rf"{_CUTS}|" + _words("soup, dressing, cookie, cake mix, brownie mix, pancake mix, biscuit, croissant, brioche, pastry")),
    Diet("Alcohol Free", r"alcohol free|non alcoholic|virgin",
         fine=(r"(?:wine|sherry|champagne|beer|malt|cider) vinegar|(?:ginger|root|birch) beer|ginger ale|"
               r"(?:rum|brandy) (?:extract|flavou?ring)|(?:wine|beer|shot|champagne) glass(?:e)?"),
         wrong=_words("""alcohol, wine, beer, ale, lager, stout, hard cider, champagne, prosecco, cava, sangria, vodka, rum,
             gin, tequila, mezcal, whiskey, whisky, bourbon, scotch, brandy, cognac, liqueur, liquor, schnapps,
             vermouth, sherry, marsala, mirin, kirsch, triple sec, cointreau, grand marnier, curacao, curaçao, kahlua,
             baileys, irish cream, amaretto, limoncello, frangelico, chambord, sambuca, ouzo, absinthe, aperol, campari,
             bitters, soju, moonshine, everclear, burgundy, merlot, pinot, chardonnay, rosé, cabernet, moscato, riesling,
             guinness, ipa, hard seltzer, malibu, jack daniel, captain morgan, creme de, crème de, st germain,
             chartreuse, jägermeister, jagermeister, pisco, cachaca, cachaça, pimm's, galliano, drambuie, angostura,
             grappa, pastis, pernod, applejack, calvados, armagnac, fireball, mead, tia maria, midori, lillet, white claw, hard lemonade, irish coffee, spiked, long island"""),
         known=f"{_PLANTS}|{_WHEAT}|{_EGGS}|{_PLAIN_DAIRY}|{_PLAIN_MEAT}|{_CUTS}|chocolate|broth|stock",
         dishes=_words("port, sake, spirits")),
)


def _plain(text: str) -> str:
    text = re.sub(r"[-‐‑–—½¼¾⅓⅔⅛⅜⅝⅞]+", " ", text.casefold().replace("’", "'"))
    # "half and half" is one thing: it must survive the split at "and".
    return re.sub(r"\s+", " ", text).replace("half and half", "cream").strip()


def _pieces(text: str) -> list[str]:
    """One thing per piece, so "gluten-free flour or regular flour" is judged twice."""
    return [p.strip() for p in re.split(r"[,;:()./\n]|\b(?:and|or)\b", _plain(text)) if p.strip()]


def _wrong_in(diet: Diet, piece: str, *, dishes: bool) -> list[str]:
    if re.search(rf"(?<!not )\b(?:{diet.said})\b", piece):
        return []
    piece = re.sub(rf"\b(?:{diet.fine}|{_PANS})s?\b", " _ ", piece)
    names = diet.wrong.split("|") + (diet.dishes.split("|") if dishes and diet.dishes else [])
    # Longest name first, so "all purpose flour" is not read as just "flour".
    pattern = "|".join(sorted(names, key=len, reverse=True))
    return [m.group(1) for m in re.finditer(rf"\b({pattern})(?:e?s)?\b", piece)]


def _unknown_in(diet: Diet, line: str) -> str:
    """What in the name of this ingredient is not known to fit the diet, or "". Text in brackets
    and after a comma is how to prepare it; only the names of wrong foods are looked for there."""
    name = re.split(r"[,;]", re.sub(r"\([^)]*\)?", " ", _plain(line)))[0]
    said = rf"\b(?:{diet.said})\b"
    foods = f"{diet.fine}|" + "|".join(sorted(diet.known.split("|"), key=len, reverse=True))
    if re.search(rf"(?<!not ){said}", name):  # "vegan mayo": the recipe says it fits
        return ""
    rest, found = re.subn(rf"\b(?:{foods})(?:e?s)?\b", " ", name)
    words = [w for w in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", rest)
             if w not in _PLAIN_WORDS and w.rstrip("s") not in _PLAIN_WORDS and w.removesuffix("es") not in _PLAIN_WORDS
             and w.removesuffix("'s") not in _PLAIN_WORDS]
    if words:
        return " ".join(words[:3])
    return "" if found else (name.strip() or "an empty line")


def diet_problem(tag: str, recipe: dict, settings: TagSettings) -> str:
    """Why a diet tag must not be added to this recipe, or ""."""
    key = name_key(tag)
    diet = next((d for d in DIETS if key in (name_key(d.name), name_key(settings.canonical(d.name) or d.name))), None)
    if diet is None:
        # On the list: a person OKs it for each recipe (TagSettings.asks_first). A new name: no.
        return "Companion can't check this diet" if re.search(r"\bfree$", key) and not settings.canonical(tag) else ""
    lines = [line for line in (ingredient_line(i) for i in recipe.get("recipeIngredient") or [])
             if line and not line.startswith("[")]
    if not lines:
        return "no ingredients to check it against"
    for line in lines:
        for piece in _pieces(line):
            found = _wrong_in(diet, piece, dishes=True)
            if found:
                return f"the ingredients have {found[0]}"
    for line in lines:
        unknown = _unknown_in(diet, line)
        if unknown:
            return f"not sure about {unknown}"
    # A word that is in the ingredients was judged there ("flour" in a step is the almond flour).
    judged = " ".join(_plain(line) for line in lines)
    for step in recipe.get("recipeInstructions") or []:
        for sentence in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or ""):
            found = [w for piece in _pieces(sentence) for w in _wrong_in(diet, piece, dishes=False)]
            served_with = re.search(r"\b(?:with|over|on|onto)\b(.*)", _plain(sentence))
            if served_with:
                found += [w for piece in _pieces(served_with.group(1)) for w in _wrong_in(diet, piece, dishes=True)]
            for word in found:
                if not re.search(rf"\b{re.escape(word)}(?:e?s)?\b", judged):
                    return f"a step names {word}"
    return ""
