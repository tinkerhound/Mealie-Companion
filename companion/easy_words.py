"""Easy to follow without the AI, for English: a step cut into actions in the recipe's own words, and shorter wording.

``pieces`` finds where a sentence starts something new to do, ``own_actions`` makes actions of it, and ``shorten`` is
the wording of ADHD Friendly ("Bake for 25 to 30 minutes" -> "Bake 25-30 minutes"). Rules only: nothing is made up, and
where a rule is not certain the text stays as it is.
"""

from __future__ import annotations

import re

from . import measures

# Words that start something to do. A word that is also a food or a tool counts only before a word of ``_AFTER``.
_VERBS = """add adjust arrange assemble bake baste beat blend boil braise break bring broil carve check chill chop
combine continue cook cover crack crumble crush cut deglaze dice dip discard dissolve divide drain dredge drizzle empty
enjoy fill finish flatten flip fluff fold freeze fry garnish grate grease grind insert keep knead ladle lay leave let lift
lower make marinate mash melt mince move pat peel pierce poach pour preheat press pull punch put reduce refrigerate reheat
remove repeat reserve return rinse roast rotate rub saute sauté scatter scoop scrape sear season separate serve shake
shred sift simmer skim slide soak spread sprinkle squeeze stack stir store strain stuff swap swirl take taste tear tent
thaw tip toss transfer trim turn unmold use wait wash whip whisk wipe wrap blanch blot caramelize gather grab infuse invert nestle
parboil poke prop push render score steep stretch throw tilt tuck uncover unroll""".split()
_ALSO_NOUNS = """allow brown brush butter coat cool core cream dust flour form grill heat layer line measure mix oil pinch
place plate rest roll salt set shape slice smooth spoon spray stand start steam toast top warm zest process pulse
switch char crisp hold run split tie work""".split()
_AFTER = (r"the|a|an|your|each|every|it|them|this|that|these|those|with|both|all|half|some|any|over|off|in|into|on|onto|"
          r"out|up|down|aside|for|until|to|through|completely|well|again|about|at|one|two|three|four|as|\d+")
_VERB = (rf"(?:(?:{'|'.join(_VERBS)})(?=\s+\w|\s*,|[.!]?$)"
         rf"|(?:{'|'.join(_ALSO_NOUNS)})(?=\s+(?:{_AFTER})\b))")
_HOW = r"(?:(?:\w+ly|slowly|just|now|also)\s+)?"
_START = re.compile(rf"{_HOW}{_VERB}", re.I)
_CUT = re.compile(
    rf"(?P<which>,?\s+after\s+which\s+(?:you\s+)?)(?={_HOW}{_VERB})"
    rf"|(?P<comma>\s*,\s*(?:and\s+then\s+|and\s+|then\s+)?|\s+(?:and\s+)?then\s+)(?={_HOW}{_VERB})"
    rf"|(?P<plain>\s+and\s+)(?={_HOW}{_VERB})"
    rf"|(?P<never>\s*,?\s+(?:and|but)\s+)(?=(?:do\s+not|don[’']t|never)\s)"
    rf"|(?P<lead>\s*,?\s+(?:and|but)\s+)(?=if\s|when\s|leftovers\s|in\s+(?:a|an|another)\b[^,.;]*?\b{_VERB})", re.I)
_TIME = re.compile(r"\d\s*(?:-\s*\d+\s*)?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b|\bovernight\b", re.I)
_UNTIL = re.compile(r"\buntil\b", re.I)
_BOIL = re.compile(r"\bbring\b.*\b(?:boil|simmer)\b|\bpre-?heat\b|\bheat\b.*\boven\b", re.I)
_SHORTENED = re.compile(r"\b(?:approx|min|mins|hr|hrs|sec|tbsp|tsp|oz|lb|lbs|e\.g|i\.e|no|ca|vs|etc)\.$", re.I)
_NEVER = re.compile(r"\b(?:do\s+not|don[’']t|never|must\s+not|avoid)\b", re.I)
_CAREFUL = re.compile(r"^(?:warning|caution|careful|be\s+careful|take\s+care|danger|important|do\s+not|don[’']t|never|avoid|"
                      r"make\s+sure\s+(?:not|you\s+do\s+not|you\s+don[’']t))\b", re.I)

SMALL = 10  # words: two small things to do that fit in this are one action
SMALL_LAST = 12  # and with a time or a sign at the end, after which something new starts anyway


def sentences(text: str) -> list[str]:
    """The sentences of a step. A warning in two halves ("...; cover it with a lid.") is one sentence."""
    out: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+(?=[\"'(]?[A-Z0-9])", " ".join(text.split())):
        if out and _SHORTENED.search(out[-1]):
            out[-1] += f" {part}"
        elif part:
            out.append(part)
    cut: list[str] = []
    for part in out:
        cut += [part] if is_warning(part) else [x for x in re.split(r"(?<=;)\s+", part) if x]
    return cut


def is_warning(sentence: str) -> bool:
    """It says what not to do, or to be careful, from its first words on: "If the oil smokes, do not add water"."""
    first = re.split(r"(?<=;)\s", sentence)[0]
    if len(sentence) > len(first) and _NEVER.search(sentence):  # "The handle is hot; never leave it on the edge."
        return True
    return bool(_CAREFUL.match(sentence) or (re.match(r"if\b", sentence, re.I) and _NEVER.search(first)))


def warnings(text: str) -> list[str]:
    """The warnings with more than one part. Half of one can say the opposite, so they are never cut."""
    return [s for s in sentences(text)
            if is_warning(s) and re.search(r";|:\s|,\s*(?:but|and|or|instead|just|only)\b|\b(?:and|but|or|instead)\b|,\s",
                                           s)]


def _depth(text: str, at: int) -> int:
    return text.count("(", 0, at) - text.count(")", 0, at)


def pieces(sentence: str) -> list[tuple[str, str]]:
    """A sentence cut where something new to do starts: (the words between, the piece)."""
    if is_warning(sentence) or re.match(r"if\b", sentence, re.I):
        return [("", sentence)]
    out: list[tuple[str, str]] = []
    start, between = 0, ""
    for m in _CUT.finditer(sentence):
        here = sentence[start:m.start()]
        if _depth(sentence, m.start()) or not here.strip():
            continue
        if m.group("never") and re.search(r"\b(?:so|until|while|if|that)\b", here, re.I):
            continue  # "so they roast and do not steam"
        if m.group("plain") and (_UNTIL.search(here) or re.match(r"\s*(?:let|leave|allow|use)\b", here, re.I)):
            continue  # "until soft and brown", "let it cool and set"
        if not m.group("which") and not only_says(here.strip()) and not (_START.match(here.strip()) or _lead_done(here)):
            continue  # "In a large bowl, whisk ...": nothing to do yet
        if len(here.split()) < 2 and not _TIME.search(here):
            continue  # "Cover and simmer", "Peel, core and slice the apples"
        out.append((between, here.strip()))
        start, between = m.end(), m.group(0)
        if m.group("lead") and re.match(r"if\b", sentence[start:], re.I):
            break
    out.append((between, sentence[start:].strip()))
    return out


def _lead_done(here: str) -> bool:
    """"While the rice rests, stir in the spinach": the words before the comma are the lead, and it does start with
    something to do after them."""
    lead, comma, rest = here.partition(",")
    return bool(comma and any(_START.match(x.strip()) for x in [rest, *rest.split(",")]))


def waits(text: str) -> bool:
    """Something has to be ready before the next thing."""
    return bool(_TIME.search(text) or _UNTIL.search(text) or _BOIL.search(text))


def _sentence(text: str) -> str:
    text = text.strip().rstrip(",;").strip()
    if not text:
        return ""
    return text[:1].upper() + text[1:] + ("" if text[-1] in ".!?)" and text[-1] != ")" else ".")


def lower_first(text: str) -> str:
    return text if re.match(r"[A-Z]{2}|I\b", text) else text[:1].lower() + text[1:]


_WHILE = r"while\s+(?:the|it|they|this|that|those|these)\b[^,;:()]*"


def same_time(piece: str) -> str:
    """"Meanwhile, rinse the rice" and "While the rice rests, stir" with "At the same time" in front."""
    m = re.match(r"(?:meanwhile|in the meantime|at the same time)\s*,?\s+(?=\w)", piece, re.I)
    if m:
        return f"At the same time: {lower_first(piece[m.end():])}"
    m = re.match(rf"({_WHILE}),\s*(.+)", piece, re.I | re.S)
    if m:
        return f"At the same time ({lower_first(m.group(1).strip())}): {lower_first(m.group(2))}"
    m = re.match(rf"(.+?),?\s+({_WHILE}?)([.!]?)$", piece, re.I | re.S)
    if m and re.search(r"\bwhile\b", m.group(2), re.I) and not re.search(r"\bwhile\b", m.group(1), re.I):
        return f"At the same time ({m.group(2).strip()}): {lower_first(m.group(1))}{m.group(3)}"
    return piece


def count(text: str) -> int:
    """How many words. The other sizes of an amount, "(32 oz / 905 g)", don't make a step longer."""
    return len(measures.unmeasured(text).split())


def _fits(whole: str, last: str) -> bool:
    return len(shorten(measures.unmeasured(whole)).split()) <= (SMALL_LAST if waits(last) else SMALL)


def own_actions(text: str, short: bool = False) -> list[str]:
    """The step cut into actions, in its own words. ``short``: two small things that belong together are one action."""
    out: list[str] = []
    for sentence in sentences(text):
        if short and is_chat(sentence):
            continue
        found: list[str] = []
        joined = 1
        for between, piece in pieces(sentence):
            whole = ""
            if found and short and joined < 2 and not waits(found[-1]) and between and "after" not in between.lower():
                plain = not re.search(r",|\band\b", found[-1])
                whole = f"{found[-1]} and {piece}" if plain else f"{found[-1]}, then {piece}"
            if whole and not re.match(r"(?:if|when|leftovers|do not|don[’']t|never)\b", piece, re.I) and _fits(whole, piece):
                found[-1] = whole
                joined += 1
            else:
                found.append(piece)
                joined = 1
        out += [x for x in (_sentence(same_time(p)) for p in found) if x]
    return out


# What may not get lost when a step is made shorter: what is done, how, and the sign that it is ready. Small talk may.
_MATTERS = """bake baste beat blend boil braise broil brown chill chop coat combine cool cover crisp crush cut deglaze dice
dissolve drain dredge flip fluff fold freeze fry grate grease grill knead line marinate mash melt mince peel pierce poach
press refrigerate reheat remove repeat reserve return rinse roast rotate rub scrape sear season shake sift simmer skim slice
soak sprinkle squeeze steam stir strain swap swirl thaw toast toss trim turn warm wash whip whisk wipe wrap
uncovered lid foil fridge freezer rack paper gently slowly gradually constantly continuously occasionally frequently often
loosely tightly evenly finely thinly roughly lightly vigorously carefully single layer separate room cold
golden tender soft thick thickened smooth doubled bubbly bubbling translucent wilted dry overlapping remaining batches
once twice side sides serve more firmly low medium high same""".split()
_WHY = re.compile(r",?\s*\b(?:so\s+(?:that\s+)?(?:the|they|it|you|your|all|each|every)|because|which|to\s+(?:help|make\s+sure|"
                  r"ensure|allow|prevent))\b[^.;,]*", re.I)

_DANGER = re.compile(r"\b(?:hot|steam|burns?|scalds?|splash(?:es)?|spits?|splatters?|fire|raw|poisonous|toxic|sharp)\b", re.I)


# How soon: (what the step says, what a shorter version may say for it). "All at once" is not "at once".
_NOW = (r"\b(?:right\s+away|straight\s*away|immediately|(?<!all\s)at\s+once|as\s+soon\s+as\s+(?:possible|you\s+can)|promptly|"
        r"without\s+delay|instantly)\b")
_SOON = [(re.compile(says, re.I), re.compile(may, re.I)) for says, may in (
    (_NOW, _NOW),
    (r"\ball\s+at\s+once\b", r"\b(?:all\s+at\s+once|in\s+one\s+go|all\s+together)\b"),
    (r"\bas\s+soon\s+as\b(?!\s+(?:possible|you\s+can)\b)", r"\b(?:as\s+soon\s+as|once|when|the\s+moment)\b"),
    (r"\b(?:quickly|rapidly)\b", r"\b(?:quick(?:ly)?|rapidly|fast)\b"),
    (r"\b(?:just|right|shortly)\s+before\b", r"\bbefore\b"))]


# How far something goes: "cool completely" may not become "cool". "All the way to the edge" says it without the word, and "fully cooked ham" is what it is.
_FAR = re.compile(r"\b(?:completely|entirely|fully|totally|thoroughly|all\s+the\s+way(?!\s+(?:(?:up|down)\s+)?to\b)|vollständig|völlig|komplett|gänzlich)\b"
                  r"(?!\s+(?:optional|up\s+to\s+you|fine|ok|okay|normal|different|safe)\b|[\s-]+cooked\s+(?:\w+\s+)?(?:ham|sausages?|bacon|meatballs?|turkey|shrimps?|prawns?)\b)", re.I)
# Other words for it: always, for cooling, for melting and mixing, for "thoroughly".
_FAR_TOO = re.compile(r"\b(?:very\s+well|ganz|auskühlen|ausgekühlt)\b|\b(?:cook|heat|warm|bake|thaw)\w*\s+(?:[\w'’-]+\s+){0,3}?through\b", re.I)
_COLD = re.compile(r"\b(?:room\s+temperature|cold|no\s+longer\s+warm|zimmertemperatur|kalt)\b", re.I)
_MIXED = re.compile(r"\b(?:until|once|when|bis|sobald)\b[^.;,]*\b(?:dissolved|melted|combined|incorporated|absorbed|blended|mixed|no\s+lumps|aufgelöst|geschmolzen|vermischt|vermengt)\b", re.I)
_WELL = re.compile(r"\bwell\b", re.I)
_COOLS = re.compile(r"cool|chill|(?:ab|aus)(?:ge)?kühl", re.I)
_MIXES = re.compile(r"^(?:dissolv|melt|combin|incorporat|absorb|blend|mix|smooth|aufgelöst|geschmolzen|vermischt|vermengt)", re.I)
_SMALL = "then with until they them have been from this that when once before after into over wird sind dann nach noch lassen".split()
# What the word can belong to. Not "let" (the word after it counts), and no word that is mostly a food or a thing ("cool the butter completely").
_DOES_FAR = [*(set(_VERBS) - set("continue keep leave let make take use wait".split())), *"brown brush coat cool crisp grill heat mix rest smooth spray warm".split()]
_CLAUSE = re.compile(r"[.!?;:]\s*|,\s*(?!(?:until|or|for|bis|oder)\b)|\b(?:and|then|und|dann)\b", re.I)


def how_far_lost(step_text: str, actions: list[str], same) -> list[str]:
    """The words such as "completely" that the actions lost. Said twice of one thing ("Cool completely. Once completely cool, ...") is once enough,
    and other words for it are fine ("until cold", "until dissolved"), when they are said of the same and the step did not have them for something else.
    ``same`` as in ``left_out``."""
    def names(clause: str, words: list[str]) -> bool:
        return any(w == x or same(w, x) for w in re.findall(r"\w+", clause.lower()) for x in words)

    new = [c for a in actions for c in _CLAUSE.split(a) if c.strip()]
    others = " . ".join(c for c in _CLAUSE.split(step_text) if not _FAR.search(c))
    more = {p: len(p.findall(" . ".join(new))) - len(p.findall(others)) for p in (_FAR_TOO, _COLD, _MIXED, _WELL)}
    free, seen, asked = [len(_FAR.findall(c)) for c in new], [], []
    for m in _FAR.finditer(step_text):
        before, after = (re.findall(r"\w+", x.lower()) for x in (re.split(r"[.!?;]", step_text[:m.start()])[-1], re.split(r"[.,!?;:]", step_text[m.end():])[0]))
        beside = [w for w in after[:1] + before[:-6:-1] if names(w, _DOES_FAR)][:1] or [w for w in before[-1:] + after[:1] if len(w) > 3 and w not in _SMALL]
        if names(" ".join(beside), seen):
            continue
        seen += beside
        if (at := next((n for n, c in enumerate(new) if free[n] and names(c, beside)), None)) is not None:
            free[at] -= 1
            continue
        there = any(names(c, beside) for c in new)
        fine = [_FAR_TOO, *([_COLD] if any(_COOLS.search(w) for w in beside) else ()), *([_MIXED] if any(_MIXES.search(w) for w in beside) else ()),
                *([_WELL] if m.group(0).lower() == "thoroughly" else ())]
        other = next((p for p in fine if more[p] > 0 and any(p.search(c) and (not there or names(c, beside) or not names(c, _DOES_FAR)) for c in new)), None)
        if other:
            more[other] -= 1
        else:
            asked.append(" ".join(m.group(0).split()))
    # A word that is left over may stand for a lost one, but not when it went to something the step says without it: "Cool. Grease the pan completely."
    plain = [w for w in re.findall(r"\w+", others.lower()) if names(w, _DOES_FAR)]
    return asked[sum(n for n, c in zip(free, new) if n and not names(c, plain)):]


_CHAT = re.compile(r"^(?:okay|ok|alright|all right|first things first|this is|that[’']s|it[’']s|you[’']ll love|you will love|trust me|"
                   r"yum|voil|here[’']s|here comes|now for|now comes|now it[’']s|enjoy)\b|!$", re.I)


def is_chat(sentence: str) -> bool:
    """Small talk: "Okay, first things first: get your rice going!". Nothing to do, to measure or to look out for."""
    words = re.findall(r"[a-z]+", sentence.lower())
    return bool(_CHAT.search(sentence.strip()) and not re.search(r"\d", sentence) and not _NEVER.search(sentence)
                and not is_warning(sentence) and not re.search(_NOW, sentence, re.I) and not _START.match(sentence) and not _UNTIL.search(sentence)
                and not re.search(r"\b(?:no|not|without|contains?|allerg\w*|careful\w*|hot|if|or|may|might|optional)\b|n[’']t\b", sentence, re.I)
                and not any(w == m for w in words for m in _MATTERS)) or bool(re.fullmatch(r"enjoy[.!]?", sentence.strip(), re.I))


def left_out(step_text: str, actions: list[str], same) -> list[str]:
    """What of ``_SOON`` and ``_MATTERS`` a shorter version lost. ``same(a, b)`` tells whether two are forms of one word.
    An explanation may go, but not one that warns ("because the steam is very hot")."""
    told, new = _WHY.sub(" ", step_text.lower()), " ".join(actions).lower()
    had, said = re.findall(r"[a-z]+", told), re.findall(r"[a-z]+", new)
    gone = [m.group(0) for says, may in _SOON if (m := says.search(told)) and not may.search(new)]
    gone += [w for w in had if any(w == m or (len(m) > 3 and w.startswith(m[:-1]) and same(w, m)) for m in _MATTERS)
             and not any(w == x or same(w, x) for x in said)]
    gone += [w for w in _DANGER.findall(step_text.lower()) if not any(w == x or same(w, x) for x in said)]
    return list(dict.fromkeys(gone))


# --- a piece that lost its place ------------------------------------------------------------------------

_LINK = re.compile(r"^(?:after\s+which|and\s+then|then|and|next|after\s+that)\b\s*,?\s*(?:you\s+)?(?=\w)", re.I)
_LOOSE = re.compile(r"^(?:until\b|or\b|but\b|so\s+(?:that|the|they|it)\b|which\b|for\s+(?:(?:about|at\s+least|up\s+to|another)"
                    r"\s+)?\d[\d\s./to-]*(?:seconds?|minutes?|hours?|days?)\b(?!\s*[,:]\s*\w)|"
                    r"(?!(?:using|working|starting|beginning|being|bring|spring|during|everything|nothing|warning|king|icing|filling|topping|dressing|"
                    r"stuffing|frosting|pudding|dumpling)\b)[a-z]+ing\b(?=[^,]*$))", re.I)
_SAYS = re.compile(r"^(?:contains\b|(?:it|this|they|these)\s+\w+|the\s+\w+(?:\s+\w+)?\s+(?:will|is|are|should|may|can|"
                   r"keeps?)\b)", re.I)

_AMOUNT = re.compile(r"^(?:then\s+|and\s+)?(?:about\s+)?(?:[\d½⅓⅔¼¾⅛]|(?:one|two|three|four|five|six|half|(?:an?|the)\s+(?:third|quarter|half|rest|"
                     r"remaining))\b)", re.I)
_DOES = re.compile(rf"\b(?:is|are|will|was|were|should|can|may|must|makes?|serves?|keeps?|needs?|has|have|goes|go|takes?)\b|"
                   rf",\s*(?:then\s+)?(?:{_HOW})(?:{'|'.join(_VERBS + _ALSO_NOUNS)})\b", re.I)


def strip_link(text: str) -> str:
    """"After which you tip them into a bowl." -> "Tip them into a bowl."""
    rest = _LINK.sub("", text, count=1)
    return rest[:1].upper() + rest[1:] if rest != text else text


def is_loose(text: str) -> bool:
    """A piece that can't stand alone: "Until the edges are browned.", "One quarter of the white sauce."."""
    if _START.match(text) or is_warning(text):
        return False
    return bool(_LOOSE.match(text) or (_AMOUNT.match(text) and not _DOES.search(text)))


_STATE = re.compile(r"^(?:(?:just|still)\s+)?(?:remains?|stays?|looks?|feels?|seems?|appears?|becomes?|(?:begins?|starts?)\s+to)\b", re.I)


def rest_of_sign(step_text: str, text: str) -> str:
    """The second half of an "until", cut off as if it were something to do: "Remain soft in the center." from "until
    golden at the base but remain soft in the center". Returns how it goes on there ("but remain soft in the center"),
    "" if it is not one."""
    found = _STATE.match(text)
    if not found or not one_sentence(text):
        return ""
    words = re.findall(r"[\w'’-]+", text.lower())
    for sentence in sentences(step_text):
        until = _UNTIL.search(sentence)
        if not until:
            continue
        sign = sentence[until.end():]
        for m in re.finditer(rf"\b(and|but|yet)\s+(?={re.escape(found.group(0))}\b)", sign, re.I):
            there = re.findall(r"[\w'’-]+", sign[m.end():].lower())
            if sum(w in there for w in words) * 4 >= len(words) * 3:
                return f"{m.group(1).lower()} {lower_first(text)}"
    return ""


def only_says(text: str) -> bool:
    """Nothing to do: "It will still be hot."."""
    return bool(_SAYS.match(text))


def attach(before: str, loose: str) -> str:
    """"Roast for 25 minutes." and "Until browned." -> "Roast for 25 minutes, until browned."."""
    return f"{before.rstrip().rstrip('.!')}, {lower_first(loose)}"


def one_sentence(text: str) -> bool:
    return len(sentences(text)) == 1


def cooking_with_sign(text: str) -> list[str]:
    """The pieces of a step that name both a time and an "until": these belong in one action."""
    return [p for s in sentences(text) if not is_warning(s) for _, p in pieces(s)
            if _UNTIL.search(p) and _TIME.search(p[:_UNTIL.search(p).start()])]


# --- short wording ----------------------------------------------------------------------------------------

_KEEP_THE = r"(?!(?:rest|others?|same|last|first|second|next|more|less|day|way)\b)"
_KEEP_A = (r"(?!(?:little|few|bit|pinch|handful|splash|dash|drizzle|dozen|third|quarter|half|couple|lot|while|time|knob|"
           r"touch|minute|second|day|hour|row|cup|tablespoon|teaspoon|can|tin|jar|packet|bunch|clove|sprig|slice|piece|stick)\b)")
_RULES = [(re.compile(p, re.I), new) for p, new in (
    (r"^(?:now|next|first|finally|lastly),?\s+(?=\w)", ""),
    (r"\b(?:go\s+ahead\s+and|be\s+sure\s+to|make\s+sure\s+to|you(?:[’']ll|\s+will)?\s+(?:want|need)\s+to)\s+", ""),
    (r"\bin\s+order\s+to\b", "to"),
    (r"\buntil\s+(?:it\s+is|it[’']s|they\s+are|they[’']re)\s+", "until "),
    (r"\blet\s+(?:it|them)\s+(?=(?:cook|cool|rest|rise|stand|simmer|sit|dry|melt|soak|chill)\b)", "let "),
    (r"(\buntil\s(?:[\w'’-]+\s+){1,4}?)(?:is|are)\s+(?=\w)", r"\1"),
    (r"(\buntil\s[^.;,]*\band\s+(?:[\w'’-]+\s+){1,3}?)(?:is|are)\s+(?=\w)", r"\1"),
    (rf"^((?:{_HOW})(?:{'|'.join(_VERBS + _ALSO_NOUNS)}))\s+(?:it|them)(?=\s+(?:in|into|on|onto|to|out|off|aside|with|over|from|"
     r"at|for|until|back|up|down|and|\d))", r"\1"),
    (rf"(\b(?:and|then)\s+(?:{_HOW})(?:{'|'.join(_VERBS + _ALSO_NOUNS)}))\s+(?:it|them)(?=\s+(?:in|into|on|onto|to|out|off|aside|"
     r"with|over|from|at|for|until|back|up|down|and|\d)|[.]?$)", r"\1"),
    (r"(\d)\s+to\s+(\d+)(?=\s+(?:more\s+)?(?:seconds?|minutes?|hours?|days?)\b)", r"\1-\2"),
    (r"(?<![\d°ºFC)%])\s+for\s+(?=(?:about\s+|at\s+least\s+|up\s+to\s+|another\s+)?\d[\d\s/.–-]*"
     r"(?:more\s+)?(?:seconds?|minutes?|hours?|days?)\b)", " "),
    (rf"\bthe\s+{_KEEP_THE}(?=\w)", ""),
    (r"(\d\s+(?:cups?|tablespoons?|teaspoons?|tbsp|tsp|ounces?|oz|grams?|g|pounds?|ml))\s+of\s+", r"\1 "),
    (rf"\b(in|into|on|onto|with|over|to|through|from|of|until|and|line|grease|heat|put|use)\s+an?\s+{_KEEP_A}(?=\w)", r"\1 "),
)]
_SAME = re.compile(r"^At the same time(?:\s*\(([^()]*)\))?\s*:\s*", re.I)


def shorten(action: str) -> str:
    """The same action in fewer words. Warnings stay as they are."""
    out = []
    for sentence in sentences(action):
        if not is_warning(sentence):
            m = _SAME.match(sentence)
            lead = ""
            if m:
                lead = (_less(m.group(1)) if m.group(1) else "meanwhile") + ": "
                sentence = sentence[m.end():]
            sentence = lead + _less(sentence)
            if not out or not out[-1].endswith(";"):
                sentence = sentence[:1].upper() + sentence[1:]
        out.append(sentence)
    return " ".join(out)


def _less(text: str) -> str:
    why = re.search(r",?\s+so\s+(?:that\s+)?(?:the|they|it)\s[^.;,]*$", text.rstrip("."), re.I)
    if why and _TIME.search(text[:why.start()]) and not _DANGER.search(why.group(0)) and not re.search(r"\b(?:not|no|never|without|until)\b|\d|n[’']t\b",
                                                                 why.group(0), re.I):
        text = text[:why.start()] + "."  # "Let stand 20 minutes so that the layers set": the time says it
    for pattern, new in _RULES:
        text = pattern.sub(new, text)
    return text


def parted(action: str) -> tuple[str, str, str]:
    """An action as (the words that say it is at the same time, what to do, warnings behind it)."""
    m = _SAME.match(action)
    lead = m.group(0) if m else ""
    found = sentences(action[len(lead):])
    return lead, found[0] if found and not is_warning(found[0]) else "", " ".join(found[1:] if found and not is_warning(
        found[0]) else found)


# --- "Prepare" in ADHD Friendly ------------------------------------------------------------------------------

_PREPARE = re.compile(r"^([A-Z][a-z]+(?:\s+(?:and\s+)?[a-z]+)*?)\s+the\s+([^.,]+)\.$")


def join_prepare(lines: list[str]) -> list[str]:
    """"Dice the zucchini." "Dice the peppers." -> "Dice zucchini and peppers."."""
    groups: dict[str, list[str]] = {}
    for line in dict.fromkeys(lines):
        m = _PREPARE.match(line)
        key, food = (m.group(1), m.group(2)) if m and not m.group(1).startswith("Let") else (line, "")
        groups.setdefault(key, []).append(food)
    return [f"{verb} {listed(foods)}." if foods != [""] else shorten(verb) for verb, foods in groups.items()]


def cut_prepare(line: str, foods: list[str]) -> list[str]:
    """Back to one line for each food ("Dice the zucchini."), or the line as it is when it can't be told. ``foods``:
    what the ingredients are called."""
    first = min((m.start() for f in foods if (m := re.search(rf"\b{re.escape(f)}", line, re.I))), default=0)
    verb, rest = line[:first].strip(), line[first:].rstrip(".")
    if not verb or verb.endswith(" the"):
        return [line]
    parts = [rest] if verb == "Let" else [x for x in re.split(r",\s*|\s+and\s+", rest) if x]
    return [f"{verb} the {x}." for x in parts]


def listed(items: list[str]) -> str:
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)
