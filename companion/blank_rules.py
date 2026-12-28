"""What belongs in two details of a food or unit that Mealie leaves empty: the standard value of a unit and the shop label of a food.

Plain rules, no AI, and only for what is certain. A unit is only known when its own name says so and none of its other names says
something else. A food only when its whole name is in the list below, and only for a label that is already in this Mealie. The names are
English; ``web/blanks_page.py`` asks the AI for the other foods, when a person wants that.
"""

from __future__ import annotations

import re
from fractions import Fraction
from typing import Any, Iterable

from .same_names import aliases, key, tidy, unit_of

# The values that Mealie gives a unit with this name when it is made (checked in v3.33.0).
SIZES = {"teaspoon": (1 / 6, "fluid_ounce"), "tablespoon": (1 / 2, "fluid_ounce"), "fluid ounce": (1.0, "fluid_ounce"), "cup": (1.0, "cup"),
         "pint": (2.0, "cup"), "quart": (4.0, "cup"), "gallon": (16.0, "cup"), "milliliter": (1.0, "milliliter"), "centiliter": (10.0, "milliliter"),
         "deciliter": (100.0, "milliliter"), "liter": (1.0, "liter"), "pound": (1.0, "pound"), "ounce": (1.0, "ounce"), "gram": (1.0, "gram"),
         "kilogram": (1.0, "kilogram"), "milligram": (0.001, "gram")}
_LETTERS = {"t", "c"}  # T is a tablespoon and t a teaspoon, but not everyone writes them like that; c is a cup, a can or a clove
_NO_SIZE = {key(w) for w in ("can", "tin", "jar", "clove", "pinch", "dash", "stick", "slice", "bunch", "handful", "sprig", "head", "drop", "bottle", "bag", "box", "scoop")}


def blank_unit(unit: dict) -> bool:
    return not unit.get("standardUnit") and not unit.get("standardQuantity")


def blank_food(food: dict) -> bool:
    return not food.get("labelId")


def in_words(word: str) -> str:
    """The standard value of this unit: "1/2 fluid ounce"."""
    many, unit = SIZES[word]
    amount = Fraction(many).limit_denominator(10) if many >= 0.1 else f"{many:g}"
    return f"{amount} {unit.replace('_', ' ')}{'s' if many > 1 else ''}"


def known_unit(unit: dict) -> tuple[str, str]:
    """(the common unit that this one is, or ""; why not, when a person should know that)."""
    names = [t for t in map(tidy, (unit.get("name"), unit.get("pluralName"), unit.get("abbreviation"), unit.get("pluralAbbreviation"), *aliases(unit))) if t]
    letters = [n for n in names if n.rstrip(".").casefold() in _LETTERS]
    said: dict[str, str] = {}
    for n in names:
        if n not in letters and (word := unit_of(n) or (key(n) if key(n) in _NO_SIZE else "")):
            said.setdefault(word, n)
    if not said and letters:
        return "", f"“{letters[0]}” alone can mean more than one unit."
    if not said.keys() & SIZES.keys():
        return "", ""
    if other := next((n for n in names if n not in letters and not unit_of(n) and key(n) not in _NO_SIZE), ""):  # "metric cup", "coffee cup": it can be another size
        return "", f"Companion does not know its name “{other}”."
    said.update({unit_of(n): n for n in letters if unit_of(n) not in said})
    if len(said) > 1:
        (a, first), (b, second) = list(said.items())[:2]
        return "", f"Its names say two things: “{first}” is {a}, “{second}” is {b}."
    return next(iter(said)), ""


# --- shop labels ----------------------------------------------------------------------------------------------------

# shelf: (what people call its label, the best names first; the foods). A food that can be on two shelves (basil, corn, pepper) is not in here.
_SHELVES = {
    "vegetables": ("vegetable, veggie, veg | produce, fresh produce, greengrocer, fruit and vegetable",
                   "onion, red onion, yellow onion, white onion, green onion, spring onion, scallion, shallot, leek, garlic, carrot, celery, celery stalk, potato, sweet potato, "
                   "red potato, broccoli, cauliflower, cabbage, red cabbage, brussels sprout, kale, spinach, baby spinach, lettuce, romaine lettuce, iceberg lettuce, arugula, "
                   "zucchini, eggplant, aubergine, courgette, cucumber, bell pepper, red bell pepper, green bell pepper, yellow bell pepper, jalapeno, jalapeno pepper, "
                   "asparagus, radish, turnip, parsnip, beet, butternut squash, mushroom, button mushroom, cherry tomato, roma tomato, fresh parsley, fresh basil, "
                   "fresh cilantro, fresh thyme, fresh rosemary, fresh dill, fresh mint, fresh ginger, bok choy, fennel bulb"),
    "fruit": ("fruit | produce, fresh produce, greengrocer, fruit and vegetable",
              "apple, green apple, banana, orange, lemon, lime, grapefruit, pear, peach, nectarine, plum, grape, strawberry, blueberry, raspberry, blackberry, mango, pineapple, "
              "watermelon, cantaloupe, kiwi, avocado, pomegranate, papaya, apricot, cherry"),
    "dairy": ("dairy, dairy product, milk product | fridge, refrigerator, refrigerated, chilled",
              "milk, whole milk, skim milk, buttermilk, butter, unsalted butter, salted butter, cream, heavy cream, whipping cream, heavy whipping cream, half and half, sour cream, "
              "yogurt, plain yogurt, greek yogurt, cheese, cheddar, cheddar cheese, sharp cheddar cheese, mozzarella, mozzarella cheese, parmesan, parmesan cheese, cream cheese, "
              "cottage cheese, ricotta, ricotta cheese, feta, feta cheese, swiss cheese, gruyere, creme fraiche"),
    "eggs": ("egg | dairy, dairy product | fridge, refrigerator, refrigerated, chilled", "egg, large egg, egg white, egg yolk"),
    "meat": ("meat, meat product, butcher | meat and poultry",
             "beef, ground beef, lean ground beef, beef chuck, chuck roast, stewing beef, steak, flank steak, pork, ground pork, pork chop, pork loin, pork tenderloin, "
             "pork shoulder, bacon, ham, lamb, ground lamb, veal, sausage, italian sausage"),
    "poultry": ("poultry, chicken | meat, meat product, butcher",
                "chicken, whole chicken, chicken breast, boneless skinless chicken breast, chicken thigh, chicken drumstick, chicken wing, ground chicken, turkey, "
                "turkey breast, ground turkey"),
    "seafood": ("seafood, fish, fish and seafood, fishmonger, shellfish", "salmon, salmon fillet, cod, tilapia, halibut, haddock, trout, shrimp, prawn, scallop, mussel, clam, crab, lobster, squid"),
    "baking": ("baking, baking supply, baking product, baking good, baking ingredient, home baking | pantry, dry good",
               "flour, all purpose flour, bread flour, cake flour, whole wheat flour, sugar, white sugar, granulated sugar, cane sugar, brown sugar, light brown sugar, dark brown sugar, "
               "powdered sugar, icing sugar, confectioners sugar, baking powder, baking soda, yeast, active dry yeast, instant yeast, cornstarch, vanilla, vanilla extract, cocoa powder, "
               "unsweetened cocoa powder, chocolate chips"),
    "spices": ("spice, spices and seasonings, seasoning, spices and herbs, herbs and spices | pantry, dry good",
               "salt, sea salt, kosher salt, table salt, black pepper, ground black pepper, white pepper, cinnamon, ground cinnamon, cinnamon stick, nutmeg, ground nutmeg, cumin, "
               "ground cumin, paprika, smoked paprika, chili powder, cayenne pepper, curry powder, turmeric, ground ginger, garlic powder, onion powder, dried oregano, dried basil, "
               "dried thyme, dried rosemary, dried parsley, bay leaf, ground cloves, allspice, italian seasoning, red pepper flakes, chili flakes"),
    "grains": ("grain, pasta, rice, noodle, cereal | pantry, dry good",
               "quinoa, couscous, bulgur, barley, pearl barley, rolled oats, quick oats"),
    "pasta": ("pasta, noodle | grain | pantry, dry good", "pasta, spaghetti, macaroni, elbow macaroni, penne, linguine, fettuccine, rigatoni, fusilli, lasagna noodle, egg noodle"),
    "rice": ("rice | grain | pantry, dry good", "rice, white rice, brown rice, basmati rice, jasmine rice, long grain rice, arborio rice"),
    "condiments": ("condiment, sauce | pantry", "ketchup, mustard, dijon mustard, yellow mustard, mayonnaise, soy sauce, worcestershire sauce, hot sauce, fish sauce, oyster sauce, barbecue sauce, bbq sauce"),
    "oils": ("oil, cooking oil | condiment | pantry", "olive oil, extra virgin olive oil, vegetable oil, canola oil, sunflower oil, sesame oil, coconut oil"),
    "bread": ("bread, bakery, bread and bakery", "bread, white bread, whole wheat bread, sourdough bread, baguette, hamburger bun, hot dog bun, bagel, pita bread, naan"),
}
_SHELF_OF = {key(food): shelf for shelf, (_, foods) in _SHELVES.items() for food in foods.split(",")}
_CALLED = {shelf: [[key(name) for name in level.split(",")] for level in names.split("|")] for shelf, (names, _) in _SHELVES.items()}


_ONLY_SOME = re.compile(r"\b(?:frozen|canned|tinned|dried|free|vegan|baby|pet|deli|leftovers?)\b", re.I)  # "Vegetables, frozen": not where the fresh ones are


def _parts(name: Any) -> set[str]:
    """"🥛 Dairy & Eggs": dairy, egg, and the whole."""
    if _ONLY_SOME.search(tidy(name)):
        return set()
    text = re.sub(r"[^\w\s&/,+'’-]|_", " ", tidy(name).casefold())
    return {key(p) for p in (text, *re.split(r"[&/,+]|\band\b", text))} - {""}


def shelves(labels: Iterable[dict]) -> dict[str, dict]:
    """The label for each shelf. With two that fit as well, there is none."""
    known, out = [(label, _parts(label["name"])) for label in labels], {}
    for shelf, levels in _CALLED.items():
        for level in levels:
            fits = [(label, parts) for label, parts in known if parts & set(level)]
            if len(fits) > 1:  # "Dairy" beside "Dairy & Eggs"
                fits = [x for x in fits if len(x[1]) == 1]
                best = min((level.index(p) for _, parts in fits for p in parts), default=0)  # "Meat" beside "Meat products"
                fits = [x for x in fits if level[best] in x[1]]
            if len(fits) == 1:
                out[shelf] = fits[0][0]
            if any(parts & set(level) for _, parts in known):
                break
    return out


def label_for(food: dict, by_shelf: dict[str, dict]) -> dict | None:
    return by_shelf.get(_SHELF_OF.get(key(food.get("name")), ""))
