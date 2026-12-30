"""FOOD_NAMES: one way of writing the names of foods, "olive oil" or "Olive Oil". Only capitals ever change, never a letter or a space.

The styles are those of ``options.FOOD_STYLES``. As cookbooks and Mealie's own list of foods do it, ``lower`` keeps the capital of a name:
"Greek yogurt", "Dijon mustard". Which words are names is the list below. A word with a capital that is not in it can be a brand ("smoked Fage") or
just the way someone writes ("Olive Oil"), see ``styled``. MY_FOOD_NAMES are names of the owner's own: they go before both lists, in every style.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

LOWER, ALL_LOWER, TITLE, SENTENCE, UPPER, AS_WRITTEN = "lower", "all_lower", "title", "sentence", "upper", "as_written"

# Always written like this, also as a part of a longer name. Not here: words that are mostly something else (turkey, china, japan, jack, chile, napa,
# java, bologna, polish), and cheeses and wines that cookbooks write small (cheddar, gouda, champagne): those are in _COMMON.
_NAMES = """
Brussels Swiss Chinese Italian Dutch Greek Gruyère Parmesan Romano English Brazil Dijon Worcestershire Worcester Arborio Kalamata Marsala
African Alaskan American Amish Arabic Argentine Argentinian Asian Australian Austrian Bavarian Belgian Brazilian British Californian Canadian Caribbean
Chilean Cornish Cuban Danish Egyptian Ethiopian European Filipino Finnish French German Hawaiian Himalayan Hungarian Icelandic Indian Indonesian Iranian Irish
Israeli Jamaican Japanese Javanese Kashmiri Korean Lebanese Malaysian Mediterranean Mexican Moroccan Neapolitan Nordic Norwegian Oaxacan Persian Peruvian
Portuguese Roman Scandinavian Scotch Scottish Sicilian Spanish Swedish Syrian Taiwanese Thai Tunisian Turkish Tuscan Ukrainian Vietnamese Welsh
Cajun Creole Celtic Christmas
Aleppo Anaheim Angus Antarctic Arctic Assam Atlantic Baja Bordeaux Boston California Carnaroli Carolina Castelvetrano Cerignola Ceylon Darjeeling Dungeness
Florida Fresno Genoa Hokkaido Idaho Jerusalem Kentucky Kobe Kona Louisiana Madagascar Madeira Madras Maine Maldon Marcona Maui Medjool Modena Montreal
Nashville Oaxaca Pacific Parma Peking Seville Shanghai Sichuan Szechuan Szechwan Tahitian Tennessee Texas Valencia Vermont Vidalia Vienna Virginia
Afghan Albanian Algerian Andalusian Armenian Balinese Bangladeshi Basque Bengali Bolivian Breton Bulgarian Burmese Calabrian Cambodian Cantonese Catalan Colombian
Corsican Cretan Croatian Cypriot Czech Dominican Ecuadorian Emirati Eritrean Estonian Flemish Galician Georgian Ghanaian Goan Guatemalan Haitian Honduran Iberian
Ibérico Iraqi Jewish Jordanian Kenyan Kurdish Laotian Latvian Ligurian Lithuanian Maltese Mongolian Nepalese Nepali Nicaraguan Nigerian Okinawan Pakistani Palestinian
Panamanian Piedmontese Provençal Punjabi Romanian Salvadoran Sardinian Saudi Senegalese Serbian Singaporean Slovak Slovenian Somali Southwestern Sudanese Sumatran
Tibetan Umbrian Uruguayan Uzbek Venetian Venezuelan Yemeni Yucatán
Alabama Alaska Alsace Arizona Arkansas Beijing Brittany Calabria Canada Catalonia Chicago Colombia Cornwall Cumberland Denver Detroit Devon Devonshire Ecuador England
Espelette Ethiopia France Georgia Germany Greece Hawaii Hunan India Indonesia Ireland Italy Jamaica Kenya Korea Kyoto Lancashire London Maryland Memphis Mexico
Michigan Mississippi Missouri Mumbai Naples Normandy Norway Okinawa Oregon Osaka Peru Piedmont Portugal Provence Sardinia Scotland Shaoxing Shaohsing Sicily Singapore
Spain Sumatra Taiwan Thailand Tokyo Tuscany Umbria Urfa Vietnam Washington Wisconsin Yorkshire Yunnan
Monterey Roquefort Barolo Beaujolais Chablis Chianti Riesling Rioja Sancerre Sauternes
Alfredo Anjou Bartlett Bibb Bing Bosc Braeburn Bramley Brandywine Caesar Clapp's Comice Cortland Desiree Elstar Fuji Gravenstein Hass Honeycrisp Jonagold Kennebec Macoun
McIntosh Montmorency Rainier Roma Winesap
Cadbury Campbell's Lindt Nilla Ritz Swanson
Angostura Aperol Babybel Baileys Biscoff Bisquick Boursin Bovril Butterfinger Campari Cheerios Chex Cholula Cointreau Crisco Doritos Drambuie Frangelico Fritos
Ghirardelli Goya Guinness Heinz Hellmann's Hershey's Kahlúa Karo Kewpie Kikkoman Knorr Kraft Lawry's Lipton Maggi Marmite McCormick Nescafé Nesquik Nestlé
Nutella Oreo Ovaltine Pepsi Philadelphia Pillsbury Quorn Reese's Rotel Skippy Splenda Tabasco Tajín Toblerone Tostitos Triscuit Truvia Vegemite Velveeta
Belarusian Kazakh Manitoba Moldovan Nanaimo Ontario Quebec Saskatchewan
Bacardi Chobani Maltesers Nando's Pernod Quaker Rolo Skittles Skor Smarties Smirnoff Snickers Tanqueray Tofurky Twix
BBQ IPA MSG TVP 7UP V8
"""
# Several words, with a space, hyphen, dot or & between them. The longest one counts, also before a word above.
_PHRASES = """
Monterey Jack|Colby Jack|Pecorino Romano|Parmigiano Reggiano|Grana Padano|San Marzano|Thousand Island|Black Forest|Yukon Gold|Granny Smith|Pink Lady|Golden Delicious
Red Delicious|Gala apple|Cara Cara|Concord grape|Meyer lemon|Key lime|Jordan almond|Hatch chile|Hatch chili|Hatch green chile|Bermuda onion|Serrano ham|Dover sole
Manila clam|Manila mango|Buffalo sauce|Buffalo wing|Buffalo chicken|Buffalo hot sauce|Polish sausage|Polish kielbasa|Polish ham|India pale ale|XO sauce
New England|New Mexico|New Orleans|New York|New Zealand|Tex-Mex|St. Louis|Kansas City
Bob's Red Mill|Trader Joe's|Betty Crocker|Duncan Hines|King Arthur|Eagle Brand|Hidden Valley|Miracle Whip|Cool Whip|Cheez Whiz|Cheez-It|Old Bay|Mrs. Dash|Huy Fong
Frank's RedHot|Frank's Red Hot|Lyle's Golden Syrup|Tony Chachere's|Ro-Tel|Kit Kat|Rice Krispies|Grape-Nuts|Pop-Tarts|Tootsie Roll|M&M's|M&M|Jell-O|Kool-Aid
Coca-Cola|Dr. Pepper|Red Bull|Mountain Dew|Grand Marnier|Jack Daniel's|Jim Beam|Laughing Cow|Beyond Meat|Sure-Jell|Heath bar
Bird's Eye|bird's eye chili|bird's eye chilies|bird's eye chile|bird's eye chilli|bird's eye chillies|bird's eye pepper|bird's eye red chili|bird's eye red chilli
french fries|french fry|pepper jack|T-bone|T-bones|X.O. sauce|A.1. sauce|A.1. steak sauce|Lotus Biscoff|herbes de Provence|piment d'Espelette
Maris Piper|Jersey Royal|King Edward|Red Bliss|Charlotte potato|Charlotte potatoes|Russet Burbank|Cosmic Crisp|Northern Spy|Pippin apple|Cox's Orange Pippin|Cox apple
Empire apple|Envy apple|Jazz apple|Jonathan apple|Rome apple|Conference pear|Williams pear|Walla Walla|Carolina Reaper|Thompson seedless|Scotch bonnet|Gros Michel
Red Leicester|Double Gloucester|Cape Cod|Costa Rican|Dead Sea|Hong Kong|Key West|Middle Eastern|Puerto Rican|Puerto Rico|San Francisco|San Diego|South African|Sri Lanka|Sri Lankan
Latin American|Côtes du Rhône|Ben & Jerry's|Land O'Lakes|Lea & Perrins|Old El Paso
Ferrero Rocher|Milky Way|Mars bar|Saskatoon berry|Saskatoon berries|Robin Hood flour
"""
# Never a name: these get small beside a small word too, "smoked Paprika". A word that is not here and not above keeps its capital there: it can be a brand.
_COMMON = frozenset("""
asiago brie burrata camembert cheddar cheese colby cotija edam emmental emmentaler feta fontina gorgonzola gouda halloumi havarti limburger manchego mascarpone mozzarella
muenster munster paneer pecorino provolone ricotta stilton
bacon beef bone breast brisket broth cheek chicken chop crab cutlet drumstick duck egg fat filet fillet fish flank ground ham jerky lamb leg liver loin meat meatball mince
neck pork prawn rib roast salami salmon sausage shank shoulder shrimp sirloin skin steak stock tenderloin thigh trout tuna turkey veal wing yolk
apple apricot arugula asparagus avocado banana basil bean beet berry blackberry blueberry broccoli cabbage carrot cauliflower celery chard cherry chickpea chile chili chilli
chive cilantro clove coconut coriander corn cranberry cucumber date dill eggplant fennel fig floret garlic ginger grape grapefruit herb jalapeno kale leaf leaves leek lemon
lentil lettuce lime mango mint mushroom nectarine olive onion orange oregano parsley parsnip pea peach pear peel pepper peppercorn pineapple plum pomegranate potato pumpkin
radish raspberry rhubarb root rosemary sage scallion seed shallot spinach sprig sprout squash stalk stem strawberry sweetcorn thyme tomato turnip vegetable watermelon zest
zucchini courgette aubergine
allspice cardamom cayenne cinnamon cumin curry nutmeg paprika powder saffron salt seasoning spice turmeric vanilla
almond barley biscuit bran bread breadcrumb bun butter buttermilk cake cashew cereal chip chocolate cider cocoa coffee cookie couscous cracker cream crumb crust custard
dough extract flake flour fraiche fruit gelatin glaze gravy grain granola hazelnut honey hummus jam jelly juice ketchup kernel macaroni margarine marmalade marshmallow mayonnaise
milk molasses mustard noodle nut oat oatmeal oil pasta paste peanut pecan pesto pickle pie pistachio quinoa raisin relish rice salsa sauce semolina shortening shell soda
soup spaghetti spread starch sugar syrup tahini tea tofu tortilla vinegar wafer walnut water wheat wine yeast yogurt yoghurt
beer brandy burgundy cabernet chardonnay champagne merlot prosecco rum sherry vodka whiskey whisky
baby black blue bottled brown chopped cooked cooking crushed cubed diced dried dry extra fresh frozen golden grated green hot instant kosher large light medium minced
mixed organic peeled plain purple raw red roasted salted shredded sliced small smoked soft sour sweet toasted unsalted virgin white whole wild yellow
russia russian
""".split())
# The same behind "d'" and "l'", in French and Italian: "Olio d'Oliva". Any other word keeps its capital there, it is mostly a place ("jambon d'Auvergne").
_ELIDED = re.compile(r"((?:d|l|all|dall|dell|nell|sull)['’])(.+)", re.I | re.S)
_AFTER_D = frozenset("""
abricot acciuga acciughe aceto acqua agneau agnello aglio ail alga alghe amande amandes amandier aneth anice anis arachide arachides arancia arance artichaut asperge avena avoine
eau échalote échalotes épeautre épinard épices érable erbe estragon herbe herbes huile huiles huître œuf œufs oeuf oeufs oca oie oignon oignons oliva olive origan origano orge orzo uova uovo uva
""".split())
# In the middle of a title these stay small.
_SMALL = frozenset("a al and at by de del di for from in la of on or the to with".split())
_WORD = re.compile(r"[^\W_\u0300-\u036f]+(?:[\u0300-\u036f'’]+[^\W_\u0300-\u036f]+)*[\u0300-\u036f]*")
_BETWEEN = re.compile(r"[\s.&\-‐‑]{1,3}")


def _down(c: str) -> str:
    """A small letter, only where that is one letter and the same one."""
    return c.lower() if len(c.lower()) == 1 and c.lower().casefold() == c.casefold() else c


def _up(c: str) -> str:
    return c.upper() if len(c.upper()) == 1 and c.upper().casefold() == c.casefold() else c


def _is_big(c: str) -> bool:
    return _down(c) != c


def _is_small(c: str) -> bool:
    return _up(c) != c


def _starts_big(word: str) -> bool:
    return _is_big(word[0]) or word[0].isupper()  # "İ" is a capital, although it can't be made small here


def _small(word: str) -> str:
    return "".join(map(_down, word))


def _capital(word: str) -> str:
    return _up(word[0]) + _small(word[1:])


def _letters(c: str) -> str:
    """What the list compares: "É" and "e" are the same, an apostrophe is nothing."""
    return "".join(x for x in unicodedata.normalize("NFKD", c).casefold() if x.isalnum())


def _key(word: str) -> str:
    return "".join(map(_letters, word))


def _as_in(word: str, pattern: str) -> str:
    """``word`` with the capitals of ``pattern``; what it has more ("Oreos") is small."""
    big, out, n = [_is_big(c) for c in pattern for _ in _letters(c)], [], 0  # "ß" counts as two, as below
    for c in word:
        out.append(_up(c) if any(big[n:n + 1]) and _letters(c) else _down(c))
        n += len(_letters(c))
    return "".join(out)


_KNOWN = {tuple(_key(w) for w in _WORD.findall(name)): _WORD.findall(name) for name in [*_NAMES.split(), *_PHRASES.strip().replace("\n", "|").split("|")]}
_LONGEST = max(map(len, _KNOWN))


@lru_cache(maxsize=8)
def _own(text: str) -> dict[tuple, list[str]]:
    """MY_FOOD_NAMES as ``check_own`` made it, in the shape of ``_KNOWN``."""
    return {tuple(map(_key, words)): words for part in text.split(", ") if (words := _WORD.findall(part))}


def check_own(names: list[str], setting: str) -> list[str]:
    """Raises ValueError for a name that could never be found in the name of a food, or that is there in two ways of writing."""
    seen: dict[tuple, str] = {}
    for name in names:
        if any(unicodedata.category(c).startswith("C") for c in name):
            raise ValueError(f"{setting} has a character in it that can't be read")
        found = list(_WORD.finditer(name))
        if not found or not any(c.isalpha() for c in name):
            raise ValueError(f"{setting}: {name!r} has no letters")
        if not all(_BETWEEN.fullmatch(name[a.end():b.start()]) for a, b in zip(found, found[1:])):
            raise ValueError(f"{setting}: {name!r} can't be used. Between two words there can be a space, a hyphen, a dot or &")
        if (other := seen.setdefault(tuple(_key(m[0]) for m in found), name)) != name:
            raise ValueError(f"{setting} has both {other!r} and {name!r}. Keep the one that is right")
    return names


def _known(words: list[re.Match], name: str, names: dict[tuple, list[str]], taken: dict[int, str] | None = None) -> dict[int, str]:
    """The number of a word -> how the list writes it. ``taken``: words that another list has already."""
    if not names:
        return {}
    taken, longest = taken or {}, _LONGEST if names is _KNOWN else max(map(len, names))
    keys, out, at = [_key(w[0]) for w in words], {}, 0
    together = [bool(_BETWEEN.fullmatch(name[a.end():b.start()])) for a, b in zip(words, words[1:])]
    while at < len(words):
        for size in range(min(longest, len(words) - at), 0, -1):
            some = tuple(keys[at:at + size])
            found = all(together[at:at + size - 1]) and not any(n in taken for n in range(at, at + size)) and (names.get(some) or names.get((*some[:-1], some[-1].removesuffix("s"))))
            if found:
                out.update({at + n: w for n, w in enumerate(found)})
                at += size - 1
                break
        at += 1
    return out


def _is_common(word: str) -> bool:
    if elided := _ELIDED.fullmatch(word):
        return _key(elided[2]) in _AFTER_D_KEYS or _is_common(elided[2])
    key = _key(word)
    return key in _COMMON or key.removesuffix("s") in _COMMON or key.removesuffix("es") in _COMMON or key.endswith("ies") and key[:-3] + "y" in _COMMON


_AFTER_D_KEYS = frozenset(map(_key, _AFTER_D))


def _titled(word: str) -> str:
    """"Olive", and "d'Olive"."""
    elided = _ELIDED.fullmatch(word)
    return _small(elided[1]) + _capital(elided[2]) if elided else _capital(word)


def _initial(m: re.Match, name: str, shouted: bool) -> bool:
    """One capital with a dot beside it ("X.O."), or before a hyphen ("T-bone"; not in a name that is all capitals)."""
    return len(m[0]) == 1 and _is_big(m[0]) and (name[m.end():m.end() + 1] == "." or m.start() > 1 and name[m.start() - 1] == "." and name[m.start() - 2].isalnum()
                                               or not shouted and name[m.end():m.end() + 1] in tuple("-‐‑"))


def styled(name: str, style: str, own: str = "") -> str:
    """The name in this style. The same letters, and the same again when it is done twice. ``own``: MY_FOOD_NAMES, just as they are typed there."""
    if style not in (UPPER, ALL_LOWER, LOWER, TITLE, SENTENCE):
        return name
    found = list(_WORD.finditer(name))
    words, mine = [m[0] for m in found], _known(found, name, _own(own))
    if style in (UPPER, ALL_LOWER):
        one, plain_one = (_up, str.upper) if style == UPPER else (_down, str.lower)
        # "Weißwurst" would get other letters: it stays as it is.
        name = name if any(one(c) != plain_one(c) for c in name) else "".join(map(one, name))
        return _joined(name, found, [_as_in(m[0], mine[n]) if n in mine else name[m.start():m.end()] for n, m in enumerate(found)])
    known = {**_known(found, name, _KNOWN, mine), **mine}
    rest = [n for n in range(len(words)) if n not in known]
    cased = [n for n in rest if any(_is_big(c) or _is_small(c) for c in words[n])]
    longer = [w for w in (words[n] for n in cased) if sum(_is_big(c) or c.islower() for c in w) > 1]
    shouted = bool(longer) and not any(c.islower() for w in longer for c in w)  # "OLIVE OIL"
    # Not "SunButter", or the C of "vitamin C": those stay, unless the whole name is in capitals.
    plain = [n for n in rest if not _initial(found[n], name, shouted) and (shouted or _ELIDED.fullmatch(words[n]) and _is_common(words[n]) or not (any(map(_is_big, words[n][1:])) or n and len(words[n]) == 1 and _is_big(words[n])))]
    # A capital on a later word means something only beside a word that has none: "smoked Fage", but "Olive Oil".
    telling = [n for n in plain if n in cased and _key(words[n]) not in _SMALL and not ((d := _ELIDED.fullmatch(words[n])) and _starts_big(d[2]))]
    if style == SENTENCE:  # the first word has a capital anyway
        keep = not shouted and any(not _starts_big(words[n]) for n in telling if n)
    else:
        keep = not shouted and bool(telling) and not _starts_big(words[telling[0]])
    out = list(words)
    for n in plain:
        if style == TITLE:
            out[n] = _small(words[n]) if n and _key(words[n]) in _SMALL else _titled(words[n])
        elif not n or not keep or _is_common(words[n]):
            out[n] = _small(words[n])
    for n, pattern in known.items():
        title = style == TITLE and n not in mine and not any(map(_is_big, pattern)) and not (n and _key(pattern) in _SMALL)
        out[n] = _capital(words[n]) if title else _as_in(words[n], pattern)
    if style == TITLE and 0 in plain:  # "D'Olive Oil"
        out[0] = _up(out[0][0]) + out[0][1:]
    if style == SENTENCE and (0 in plain or 0 in known and 0 not in mine and not any(map(_is_big, known[0]))):
        out[0] = _capital(out[0])
    return _joined(name, found, out)


def _joined(name: str, found: list[re.Match], out: list[str]) -> str:
    text, at = [], 0
    for m, word in zip(found, out):
        text += [name[at:m.start()], word]
        at = m.end()
    return "".join([*text, name[at:]])
