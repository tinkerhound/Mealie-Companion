"""FOOD_NAMES: one way of writing the names of foods, "olive oil" or "Olive Oil". Only capitals ever change, never a letter or a space.

The styles are those of ``options.FOOD_STYLES``. As cookbooks and Mealie's own list of foods do it, ``lower`` keeps the capital of a name:
"Greek yogurt", "Dijon mustard". Which words are names is the list below. A word with a capital that is not in it can be a brand ("smoked Fage") or
just the way someone writes ("Olive Oil"), see ``styled``.
"""

from __future__ import annotations

import re
import unicodedata

LOWER, ALL_LOWER, TITLE, SENTENCE, UPPER, AS_WRITTEN = "lower", "all_lower", "title", "sentence", "upper", "as_written"

# Always written like this, also as a part of a longer name. Not here: words that are mostly something else (turkey, china, japan, jack, chile, napa,
# java, bologna, polish), and cheeses and wines that cookbooks write small (cheddar, brie, champagne).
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
Asiago Colby Cotija Emmental Emmentaler Gorgonzola Gouda Havarti Limburger Manchego Monterey Roquefort
Alfredo Anjou Bartlett Bibb Bing Bosc Caesar Fuji Hass Honeycrisp Roma
Angostura Aperol Babybel Baileys Biscoff Bisquick Boursin Bovril Butterfinger Campari Cheerios Chex Cholula Cointreau Crisco Doritos Drambuie Frangelico Fritos
Ghirardelli Goya Guinness Heinz Hellmann's Hershey's Kahlúa Karo Kewpie Kikkoman Knorr Kraft Lawry's Lipton Maggi Marmite McCormick Nescafé Nesquik Nestlé
Nutella Oreo Ovaltine Pepsi Philadelphia Pillsbury Quorn Reese's Rotel Skippy Splenda Tabasco Tajín Toblerone Tostitos Triscuit Truvia Vegemite Velveeta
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
Bird's Eye|french fries|french fry
"""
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
    big, out, n = [_is_big(c) for c in pattern if _letters(c)], [], 0
    for c in word:
        out.append(_up(c) if any(big[n:n + 1]) and _letters(c) else _down(c))
        n += len(_letters(c))
    return "".join(out)


_KNOWN = {tuple(_key(w) for w in _WORD.findall(name)): _WORD.findall(name) for name in [*_NAMES.split(), *_PHRASES.strip().replace("\n", "|").split("|")]}
_LONGEST = max(map(len, _KNOWN))


def _known(words: list[re.Match], name: str) -> dict[int, str]:
    """The number of a word -> how the list writes it."""
    keys, out, at = [_key(w[0]) for w in words], {}, 0
    together = [bool(_BETWEEN.fullmatch(name[a.end():b.start()])) for a, b in zip(words, words[1:])]
    while at < len(words):
        for size in range(min(_LONGEST, len(words) - at), 0, -1):
            some = tuple(keys[at:at + size])
            found = all(together[at:at + size - 1]) and (_KNOWN.get(some) or _KNOWN.get((*some[:-1], some[-1].removesuffix("s"))))
            if found:
                out.update({at + n: w for n, w in enumerate(found)})
                at += size - 1
                break
        at += 1
    return out


def styled(name: str, style: str) -> str:
    """The name in this style. The same letters, and the same again when it is done twice."""
    if style in (UPPER, ALL_LOWER):
        one, plain_one = (_up, str.upper) if style == UPPER else (_down, str.lower)
        # "Weißwurst" would get other letters: it stays as it is.
        return name if any(one(c) != plain_one(c) for c in name) else "".join(map(one, name))
    if style not in (LOWER, TITLE, SENTENCE):
        return name
    found = list(_WORD.finditer(name))
    words, known = [m[0] for m in found], _known(found, name)
    rest = [n for n in range(len(words)) if n not in known]
    cased = [n for n in rest if any(_is_big(c) or _is_small(c) for c in words[n])]
    longer = [w for w in (words[n] for n in cased) if sum(_is_big(c) or c.islower() for c in w) > 1]
    shouted = bool(longer) and not any(c.islower() for w in longer for c in w)  # "OLIVE OIL"
    # Not "SunButter", or the C of "vitamin C": those stay, unless the whole name is in capitals.
    plain = [n for n in rest if shouted or not (any(map(_is_big, words[n][1:])) or n and len(words[n]) == 1 and _is_big(words[n]))]
    # A capital on a later word means something only beside a word that has none: "smoked Fage", but "Olive Oil".
    telling = [n for n in plain if n in cased and _key(words[n]) not in _SMALL]
    if style == SENTENCE:  # the first word has a capital anyway
        keep = not shouted and any(not _starts_big(words[n]) for n in telling if n)
    else:
        keep = not shouted and bool(telling) and not _starts_big(words[telling[0]])
    out = list(words)
    for n in plain:
        if style == TITLE:
            out[n] = _small(words[n]) if n and _key(words[n]) in _SMALL else _capital(words[n])
        elif not n or not keep:
            out[n] = _small(words[n])
    for n, pattern in known.items():
        out[n] = _capital(words[n]) if style == TITLE and not any(map(_is_big, pattern)) else _as_in(words[n], pattern)
    if style == SENTENCE and (0 in plain or 0 in known and not any(map(_is_big, known[0]))):
        out[0] = _capital(out[0])
    text, at = [], 0
    for m, word in zip(found, out):
        text += [name[at:m.start()], word]
        at = m.end()
    return "".join([*text, name[at:]])
