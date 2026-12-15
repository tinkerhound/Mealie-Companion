"""Diet tags (Gluten Free, Dairy Free, Vegetarian, Vegan, Alcohol Free), checked against the recipe.

Someone may eat by these tags, so a missing tag is fine and a wrong one is not. The AI picks
them; this module takes one back when an ingredient or a step names something that does not fit,
or something that often doesn't (broth, sausage, oats, a mix). A "... Free" tag it knows no
words for, such as Nut Free, is never added.

It is a word list, not a label check: it can't see what is in a packaged product it doesn't
know. The tag is a help for searching, never a promise for someone with an allergy.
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
    dishes: str = ""  # also the name of the dish being made: in a step only after with / over / on


def _words(text: str) -> str:
    return "|".join(re.escape(w.strip()) for w in text.replace("\n", " ").split(",") if w.strip())


_PANS = r"(?:bread|cake|muffin|cookie|pie|biscuit|pizza|pasta) (?:pan|tin|sheet|cutter|dish|plate|stone|pot|knife)"

_MEAT = _words("""meat, beef, steak, veal, pork, ham, bacon, pancetta, prosciutto, salami, pepperoni, chorizo,
    sausage, bratwurst, kielbasa, hot dog, wiener, frankfurter, lamb, mutton, goat, venison, bison, moose, rabbit,
    chicken, turkey, duck, goose, hen, poultry, liver, meatball, hamburger, brisket, sirloin, rib, chuck,
    fish, salmon, tuna, cod, halibut, tilapia, trout, pickerel, haddock, sardine, anchovy, anchovies, shrimp, prawn,
    crab, lobster, scallop, clam, mussel, oyster, squid, calamari, seafood, worcestershire,
    caesar dressing, lard, suet, tallow, schmaltz, drippings, gelatin, gelatine, jello, jell o, marshmallow,
    broth, stock, bouillon, consomme, gravy""")
_DAIRY = _words("""milk, buttermilk, milkshake, butter, buttered, buttery, ghee, cream, creamer, creme, crème,
    cheese, cheddar, mozzarella, parmesan, parmigiano, romano, pecorino, ricotta, feta, gouda, brie, gruyere, gruyère,
    provolone, mascarpone, monterey jack, pepper jack, velveeta, queso, paneer, halloumi, yogurt, yoghurt, kefir,
    custard, whey, casein, curd, quark, gelato, whipped topping, cool whip, dulce de leche,
    caramel, toffee, fudge, nutella, chocolate, margarine, ranch, alfredo, bechamel, béchamel,
    pesto, oreo, pudding, frosting, icing""")
_VEG_FINE = (r"(?:vegetable|veggie|mushroom) (?:broth|stock|bouillon|consomme|gravy)|stock ?pot|"
             r"(?:coconut|jackfruit|tomato|mushroom) meat|oyster mushroom|(?:celery|lettuce|rhubarb) rib|"
             r"ribs? (?:of )?(?:celery|rhubarb)|ribs removed|in stock|goats? (?:cheese|milk)|"
             r"hamburger bun|hot dog bun|beef ?steak tomato(?:e)?|(?:cauliflower|portobello) steak")
_DAIRY_FINE = (r"(?:almond|coconut|oat|soy|soya|rice|cashew|hemp|macadamia|nut) (?:milk|cream|yogurt|yoghurt|butter)|"
               r"(?:peanut|cocoa|cacao|shea|apple|sunflower|sunflower seed|seed|pumpkin) butter|"
               r"cream of (?:tartar|coconut|wheat|rice)|creamed (?:coconut|corn)|"
               r"butter (?:lettuce|bean)|cream soda|cream together|bean curd")

DIETS: tuple[Diet, ...] = (
    Diet("Gluten Free", r"gluten free",
         fine=(r"(?:almond|coconut|rice|corn|chickpea|garbanzo|tapioca|potato|buckwheat|sorghum|cassava|teff|millet|"
               r"quinoa|soy|masa|arrowroot|hazelnut|banana|lentil|plantain|amaranth) "
               r"(?:flour|noodle|pasta|cracker|vermicelli)|"
               r"(?:zucchini|shirataki|glass|kelp|konjac|rice stick|cellophane) noodle|"
               r"corn tortilla|tortilla chip|spaghetti squash|(?:ginger|root|birch) beer|rice cake|"
               r"stock ?pot|in stock|cream of (?:tartar|coconut|rice)|trail mix|sour mix"),
         wrong=_words("""flour, floured, all purpose flour, whole wheat flour, bread flour, cake flour, self rising flour,
             wheat, rye, barley, spelt, farro, kamut, triticale, semolina, durum, bulgur, couscous, seitan,
             malt, malted, beer, ale, lager, stout, oat, oatmeal, granola, muesli, cereal, bran,
             panko, crouton, matzo, matzoh, breaded, breading, breadcrumb, stuffing,
             soy sauce, teriyaki, hoisin, oyster sauce, worcestershire, miso, broth, stock, bouillon, gravy, roux,
             sausage, meatball, imitation crab, licorice, oreo, graham, canned soup""")
         + r"|cream of \w+|condensed \w+",
         dishes=_words("""bread, bun, roll, baguette, bagel, ciabatta, focaccia, sourdough, brioche, pita, naan, tortilla,
             wrap, toast, biscuit, cracker, pretzel, wafer, cookie, cake, brownie, muffin, pie, crust, pastry, phyllo,
             filo, dough, pizza, waffle, pancake, croissant, doughnut, donut, ladyfinger, dumpling, wonton, gyoza, mix,
             pasta, noodle, lasagna, lasagne, spaghetti, macaroni, penne, rigatoni, rotini, fusilli, farfalle,
             fettuccine, linguine, tagliatelle, vermicelli, orzo, gnocchi, ravioli, tortellini, perogy, perogies,
             pierogi, ramen, udon, soba, dressing, seasoning packet, gingersnap, shortbread, sponge""")),
    Diet("Dairy Free", r"dairy free|non dairy|vegan|plant based", fine=_DAIRY_FINE, wrong=_DAIRY,
         dishes=_words("cookie, cake mix, brownie mix, pancake mix, biscuit, croissant, brioche, pastry")),
    Diet("Vegetarian", r"vegetarian|vegan|meatless|meat free|plant based", fine=_VEG_FINE, wrong=_MEAT),
    Diet("Vegan", r"vegan|plant based",
         fine=rf"{_VEG_FINE}|{_DAIRY_FINE}|(?:flax|chia) egg|egg (?:replacer|substitute)",
         wrong=rf"{_MEAT}|{_DAIRY}|" + _words("egg, yolk, meringue, mayonnaise, mayo, aioli, honey"),
         dishes=_words("cookie, cake mix, brownie mix, pancake mix, biscuit, croissant, brioche, pastry")),
    Diet("Alcohol Free", r"alcohol free|non alcoholic|virgin",
         fine=(r"(?:wine|sherry|champagne|beer|malt|cider) vinegar|(?:ginger|root|birch) beer|ginger ale|"
               r"(?:rum|brandy) (?:extract|flavou?ring)|(?:wine|beer|shot|champagne) glass(?:e)?"),
         wrong=_words("""alcohol, wine, beer, ale, lager, stout, hard cider, champagne, prosecco, cava, sangria, vodka, rum,
             gin, tequila, mezcal, whiskey, whisky, bourbon, scotch, brandy, cognac, liqueur, liquor, schnapps,
             vermouth, sherry, marsala, mirin, kirsch, triple sec, cointreau, grand marnier, curacao, curaçao, kahlua,
             baileys, irish cream, amaretto, limoncello, frangelico, chambord, sambuca, ouzo, absinthe, aperol, campari,
             bitters, soju, moonshine, everclear"""),
         dishes=_words("port, sake, spirits")),
)


def _plain(text: str) -> str:
    text = re.sub(r"[-‐‑–—]+", " ", text.casefold())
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


def diet_problem(tag: str, recipe: dict, settings: TagSettings) -> str:
    """Why a diet tag must not be added to this recipe, or ""."""
    key = name_key(tag)
    diet = next((d for d in DIETS if key in (name_key(d.name), name_key(settings.canonical(d.name) or d.name))), None)
    if diet is None:
        return "Companion can't check this diet" if re.search(r"\bfree$", key) else ""
    lines = [line for line in (ingredient_line(i) for i in recipe.get("recipeIngredient") or [])
             if line and not line.startswith("[")]
    if not lines:
        return "no ingredients to check it against"
    for line in lines:
        for piece in _pieces(line):
            found = _wrong_in(diet, piece, dishes=True)
            if found:
                return f"the ingredients have {found[0]}"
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
