"""A calmer title (``TITLE_TIDY``): "GRANDMA'S BEST BBQ RIBS!!!" becomes "Grandma's Best BBQ Ribs!". Plain rules, no AI.

    calm_title(name)  ->  the odd leftovers of an import go (&amp;, doubled spaces, a dash at the end, !!!)
                      ->  a title all in capitals, or all without, gets normal ones

Only what is clearly odd changes. A title with capitals and small letters keeps every one of them, and so does a title where
the rules can't be certain: German (which words are nouns?), an abbreviation nobody listed, a web address.
A word is never added or dropped.
"""

from __future__ import annotations

import html
import re
import unicodedata
from html.entities import html5

_LONGEST = 500  # characters, as in titles.py
_WORD = re.compile(r"[^\W_]+(?:['’‘´`‐‑-][^\W_]+)*")

# --- odd leftovers ------------------------------------------------------------------------------

_ENTITY = re.compile(r"&(?:#\d{1,6}|#[xX][0-9a-fA-F]{1,5}|[a-zA-Z][a-zA-Z0-9]{1,30});")
_STRAY = r"\-–—|:,;•·"
# French puts a space before ! ? : and ; so there it only goes when the title is certainly English.
_ENGLISH = {"the", "and", "with", "of", "for", "my", "best", "easy", "homemade", "to", "from", "chicken", "beef", "pork", "pie",
            "soup", "bread", "cheese", "rice", "butter", "potato", "potatoes", "baked", "grilled", "roasted", "slow", "quick"}
_FRENCH = {"le", "la", "les", "des", "du", "de", "et", "au", "aux", "avec", "un", "une", "pour", "est", "à", "sans", "en"}


def _decode(m: re.Match) -> str:
    name = m.group()[1:]
    c = html.unescape(m.group()) if name[0] == "#" else html5.get(name, m.group())  # unescape makes "¬real;" of "&notreal;"
    if c == "\xa0":
        return " "
    # "<" and ">" stay as they are written: they could turn a name into a tag
    return m.group() if c == m.group() or "<" in c or ">" in c or "\ufffd" in c or not c.isprintable() else c


def _decoded(text: str) -> str:
    for _ in range(3):  # "&amp;amp;"
        text = _ENTITY.sub(_decode, text)
    return text


def _english(text: str) -> bool:
    words = {w.casefold() for w in _WORD.findall(text)}
    return not words & _FRENCH and (bool(words & _ENGLISH) or any(w.endswith(("'s", "’s")) for w in words))


def _tidy(text: str) -> str:
    text = re.sub(r"\s{2,}|[\t\r\n]", " ", _decoded(text)).strip()
    text = re.sub(r"(?<=\w) +,(?=\s|$)", ",", text)
    text = re.sub(r"(?<=\w) +\.(?=\s*$)", ".", text)  # not "Wait ..."
    if _english(text):
        text = re.sub(r"(?<=[\w)]) +([!?:;]+)(?=\s|$)", r"\1", text)
    text = re.sub(r"([!?¡¿])\1+", r"\1", text)
    text = re.sub(r",{2,}", ",", text)
    start = re.match(rf"[\s{_STRAY}]+", text)
    if start and not re.match(r":\w+:|-ish\b", text):
        rest = text[start.end():]
        # "-18° Ice Cream" has a number there, ":)" a face
        if rest and not (rest[0].isdigit() and text[start.end() - 1] in "-–") and (rest[0] not in "()" or start.group()[-1] == " "):
            text = rest
    end = re.search(rf"[\s{_STRAY}]+$", text)
    if end and not re.search(r"(?::\w+:|&#?\w+;|(?:^|\s)[A-Z]-)$", text):  # "Grade A-"
        text = text[:end.start()]
    return text


# --- capitals -----------------------------------------------------------------------------------

# Written the same way in every title.
_AS_IS = {w.casefold(): w for w in (
    "BBQ BLT PB PBJ KFC DIY AIP GF DF USA UK NYC NY KC DC BC NC TV IPA TGI TGIF OMG MSG OJ CBD THC BYOB VIP MVP LCHF WFPB SCD FODMAP "
    "TVP XL XXL XO HP RV UFO NASA BFF BK DQ KP TJ SOS PSL AC EVOO IBS PCOS ADHD ABC ACV ATK CSA APA IHOP "
    "eBay iPhone iPad YouTube TikTok KitchenAid HelloFresh 7Up").split()}
_ROMAN = {"ii", "iii", "iv", "vi", "vii", "viii", "ix", "xi", "xii", "xiii", "xiv", "xv", "xvi"}
_SMALL = {
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "nor", "of", "on", "or", "over", "per", "the", "to", "via", "vs",
    "with", "n",
    "à", "au", "aux", "de", "des", "du", "en", "et", "la", "le", "les", "ou", "sans", "sur", "avec",
    "ala", "con", "del", "el", "las", "los", "para", "y", "al", "alla", "alle", "allo", "della", "delle", "dei", "degli", "di", "com"}
_UNITS = {"kg", "g", "mg", "ml", "cl", "dl", "cm", "mm", "lb", "lbs", "oz"}
_NUMBER = re.compile(r"\d+(?:st|nd|rd|th|s|x\d+(?:x\d+)?|kg|g|mg|ml|cl|dl|cm|mm|lb|lbs|oz)?")
_NO_VOWEL = re.compile(r"mrs?|dr|[sf]t|[js]r|vs|nth|tbsp|tsp|pt|qt|m+|h+m+|gr+|br+|sh+|pf+t")  # real words, no abbreviation
# With one of these the answer is not certain, so the title stays: German and its neighbours, or a word that can be two things.
_UNSURE = {
    "mit", "und", "der", "das", "vom", "im", "zum", "zur", "nach", "ohne", "für", "ein", "eine", "auf", "aus", "von", "art",
    "omas", "schnelle", "schneller", "schnelles", "einfache", "einfacher", "einfaches", "saftiger", "leckere", "leckerer",
    "met", "een", "het", "voor", "van", "med", "och", "og", "på", "til", "ze", "dla",
    "nicht", "wie", "bei", "beim", "oma", "opa", "gebratene", "us", "ai", "dash", "id", "ip", "pos", "gi",
    "macdonald", "macarthur", "macgregor", "mackenzie", "macleod", "deluca", "dewitt", "demarco", "leblanc", "leclair", "dimaggio", "rotel"}  # "MacDonald"?
_BEFORE_LETTER = {"vitamin", "grade", "plan", "letter", "type"}  # "Grade A"
_GERMAN = re.compile(r".*(?:kuchen|suppe|salat|braten|nudeln|kartoffeln?|eintopf|auflauf|torte|plätzchen|brötchen)$")
_LONE = {"e", "o", "z", "w", "u"}  # "and", "or", "with" in some languages
_ACCENTS = set("àâáãçéèêëíìîïñóòôõúùûœæ")
_STARTS = ":!?([{|–—•"  # what comes after one of these begins anew


def _cased(text: str) -> list[str]:
    return [c for c in text if c.isupper() or c.islower()]


def _bare(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))


def _known(word: str) -> str | None:
    """An abbreviation or a name as it is always written, also "BLTs"."""
    if word in _AS_IS:
        return _AS_IS[word]
    if word in _ROMAN:
        return word.upper()
    return _AS_IS[word[:-1]] + "s" if word.endswith("s") and len(word) > 3 and word[:-1] in _AS_IS else None


def _certain(word: str) -> bool:
    """One part of a word, in small letters: can the rules write it?"""
    if word[0].isdigit():
        return bool(_NUMBER.fullmatch(word)) or word in _AS_IS
    if len(word) == 1 or _known(word) or word in _UNITS or _NO_VOWEL.fullmatch(word):
        return True
    if any(c.isdigit() for c in word):
        return False
    return any(c in "aeiouyœæ" for c in _bare(word))


def _capital(word: str) -> str:
    known = _known(word)
    if known:
        return known
    if re.fullmatch(r"mc[a-z]{3,}", word):
        return "Mc" + word[2:].capitalize()
    return word if word[0].isdigit() else word[0].upper() + word[1:]


def _piece(word: str, first: bool) -> str:
    """A word without hyphens; an apostrophe may be in it. ``first``: it begins the title or a new part of it."""
    parts = re.split(r"(['’‘´`])", word)
    if len(parts) == 5 and parts[2] == "n":  # "Rock'n'Roll"
        return _capital(parts[0]) + "".join(parts[1:4]) + _capital(parts[4])
    if word.startswith(("xi'an", "xi’an")):  # the city, not 11
        return "Xi" + word[2:]
    if len(parts) > 2 and parts[0] in ("o", "d", "l", "all", "dall", "dell", "nell", "sull") and len(parts[2]) > 1:  # "O'Brien", "Mousse d'Abricot"
        head = parts[0].capitalize() if first or parts[0] == "o" else parts[0]
        return head + parts[1] + _capital(parts[2]) + "".join(parts[3:])
    return _capital(parts[0]) + "".join(parts[1:])


def _with_capitals(text: str) -> str:
    """``text``, all in capitals or all without, with normal ones; ``text`` itself when that isn't certain."""
    letters = [c for c in text if c.isalpha() and c not in "ªº"]
    if any(c.lower() not in _ACCENTS and not c.isascii() for c in letters):
        return text  # another script, or a language with other rules
    if re.search(r"&#?\w+;|[@_\\]|&(?:amp|nbsp|quot|apos|lt|gt)\b|://|www\.|[^\W\d]\.\w{2,}|#\D", text, re.I):
        return text
    found = [(m.start(), m.end(), m.group().lower()) for m in _WORD.finditer(text)]
    words = [w for _, _, w in found]
    parts = [p for w in words for p in re.split(r"['’‘´`‐‑-]", w)]
    if not _UNSURE.isdisjoint(parts) or not all(map(_certain, parts)):
        return text
    if len(words) > 1 and any(_GERMAN.fullmatch(w) for w in words):
        return text
    if any(re.fullmatch(r"(?:iv|vi|xi)['’]s", w) for w in words):
        return text  # Vi, or the sixth?
    if words[:1] == ["la"] or "la" in words and any(w in ("galbi", "kalbi", "style") for w in words):
        return text  # Los Angeles, or "the"?
    if text == text.upper():  # "BLT", "PB&J": short ones may be an abbreviation
        sizes = [len(p) for p in parts if p.isalpha() and p not in _SMALL and not _known(p)]
        if max(sizes, default=0) < 4 or (max(sizes) < 5 and sum(sizes) < 7):
            return text
    out, at = "", 0
    for i, (start, end, word) in enumerate(found):
        gap = text[at:start]
        before, after = gap.rstrip()[-1:], text[end:end + 1]
        first = (i == 0 or (gap.strip() in ("-", "/") and gap != gap.strip()) or (before != "" and before in _STARTS)
                 or gap[-1:] in ('"', "“", "„", "«", "'", "‘") or (before == "." and words[i - 1] not in ("vs", "dr", "mr", "mrs", "st")))
        single = len(word) == 1 and word.isalpha()
        glued = single and ((after and after in "&+.") or (gap and gap[-1] in "&+."))  # "A&W", "A.1."
        lone = single and not glued
        if lone and word in _LONE and after != "/":
            return text
        if lone and word == "w":
            new = "w"
        elif word == "n" and i:
            new = "n"  # "Mac 'n' Cheese"
        elif lone and word == "x" and i:
            new = "x" if words[i - 1][-1].isdigit() and words[i + 1:i + 2] and words[i + 1][0].isdigit() else text[start:end]
        elif word in _UNITS and i and words[i - 1].isdigit() and not gap.strip():
            new = word
        elif word in _UNITS and not single:
            return text  # "ML" without a number is something else
        elif word in _SMALL and not first and i < len(found) - 1 and not glued and words[i - 1] not in _BEFORE_LETTER:
            new = word
        else:
            pieces = re.split(r"([‐‑-])", word)
            new = "".join(p if p in "‐‑-" or (p in _SMALL and p != "n" and 0 < n < len(pieces) - 1) else _piece(p, first or n > 0)
                          for n, p in enumerate(pieces))  # "Melt-in-Your-Mouth"
        out, at = out + gap + new, end
    return out + text[at:]


def calm_title(name: str) -> str:
    """``name`` without what is clearly odd about it; ``name`` itself when nothing is, or when it isn't certain."""
    if not name or len(name) > _LONGEST:
        return name
    old = unicodedata.normalize("NFC", name)
    text = old
    for _ in range(4):  # one mark that goes can bare the next
        before, text = text, _tidy(text)
        if text == before:
            break
    cased = _cased(text)
    if len(cased) > 2 and (all(c.isupper() for c in cased) or all(c.islower() for c in cased)):
        text = _with_capitals(text)

    def said(s: str) -> list[str]:
        return [c for c in s.casefold() if c.isalnum()]
    if text == old or not said(text) or said(text) != said(_decoded(old)):  # never a word less
        return name
    return text
