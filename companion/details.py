"""Small details that change the result, and that the AI likes to leave out of clearer steps.

- The state of a food: "room temperature unsalted butter" may not become "butter". "Softened" says the same.
- What was done to a food before: "the beaten egg" may not become "the egg", unless its ingredient line says "beaten".
- An action that is more than mixing: "sift the flour" may not become "mix the flour".
- How it is done: "gently stir" may not become "stir", and "cool completely" not "cool". Folding is gentle by itself.
- How far a sign of doneness goes: "just begin to turn golden" is not "golden", and not "lightly golden".
- When and in what parts: "make it a day in advance", "a little at a time", "one at a time" and "in batches" may not just go.
- What you may leave out: "and vanilla if using" may not go or become "and vanilla", and "if you like" stays with its food.

Each old step is read beside the new steps made of it. What another new step still says about the same food is not lost. English, and
only what is certain: a detail in words that this file does not know is not noticed. A state or sign that is gone as a whole with its food or
its sentence is for the other checks. For clearer steps it is a fault (``cleanup_checks.check_suggestion``), for an Easy to follow copy a warning.
"""

from __future__ import annotations

import re

_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")

# --- the state of a food ---

# (as the old step says it, what says the same in the new ones: also the work that makes it so)
_STATES = {name: (re.compile(rf"\b(?:{said})\b"), re.compile(rf"\b(?:{same})\b")) for name, said, same in (
    ("soft", r"room[\s-]+temp(?:erature)?|softened", r"room[\s-]+temp(?:erature)?|soft(?:en\w*)?"),
    ("melted", r"melted", r"melt\w*"),
    ("cold", r"(?:ice[\s-]+)?cold|chilled|refrigerated", r"cold|chill\w*|refrigerat\w*|fridge|refrigerator|iced?|icy|ice-cold"),
    ("frozen", r"frozen", r"frozen|freez\w*"),
    ("thawed", r"thawed|defrosted", r"thaw\w*|defrost\w*"),
    ("warm", r"(?:luke)?warm|tepid", r"(?:luke)?warm\w*|tepid|heat\w*"),
    ("hot", r"hot|boiling", r"hot|boil\w*|simmer\w*|scald\w*|heat\w*|steaming"))}
# The work done to a food before. (The new steps may say any of these ways to do it: only that it was done is certain.)
_CUT = r"chop\w*|dic(?:e|ed|es|ing)|minc\w*|cut\w*|slic\w*|cub(?:e|ed|es|ing)|julienn\w*|halv\w*|hal(?:f|ves)|quarter\w*|grat(?:e|ed|er|ing)|shred\w*|zest\w*|crush\w*|pieces?|chunks?|strips?|bits|wedges|processor|blender|pulse\w*"
_DONE_BEFORE = {name: (re.compile(rf"\b(?:(?:finely|coarsely|roughly|thinly|freshly|lightly|well|very)[\s-]+)*(?:{said})\b"), re.compile(rf"\b(?:{same})\b")) for name, said, same in (
    ("whipped", r"whipped", r"whip\w*|beat\w*|whisk\w*|peaks?|fluffy"),
    ("beaten", r"beaten", r"beat\w*|whisk\w*|whip\w*|scrambl\w*|mixed|fork|egg\s+wash"),
    ("cut", r"chopped|diced|minced|sliced|cubed|julienned|grated|shredded", _CUT),
    ("mashed", r"mashed|crushed|crumbled", _CUT + r"|mash\w*|smash\w*|crumb\w*|puree\w*|ground|fork|rolling\s+pin"),
    ("toasted", r"toasted", r"toast\w*|roast\w*|brown\w*|golden"),
    ("peeled", r"peeled", r"peel\w*|skin\w*"))}
_MIXED = frozenset("mixture mix topping sauce".split())  # "the beaten egg mixture" only says which one
_STATES |= _DONE_BEFORE
# Foods that steps name although no ingredient line does, or not with this word.
_FOODS = frozenset("butter margarine shortening egg yolk white milk buttermilk cream cheese yogurt water broth stock coffee chocolate dough batter oil".split())
_STATE_OF_A_NAME = re.compile(r"\bhot\s+(?:dogs?|sauce|pepper\w*|chil\w+|paprika|fudge|mustard|chocolate|cocoa|cross)\b|\bcold[\s-]+(?:brew|cuts?|press\w*|smoked)\b|\bfrozen\s+yogurt\b"
                              r"|\bwhipped\s+cream\s+cheese\b|\bcrushed\s+(?:red|tomato\w*|ice)\b|\btoasted\s+sesame\b|\bmashed\s+potato\w*|\b(?:minced|sliced)\s+(?:meat|bread)\b")
_LINK = frozenset("is are was be being should must at to has have come comes reach reaches fully very well completely nice until once when it that which".split())
_STOP = frozenset("and or in into on onto with to for from until over then but of the a an at is are it them".split())

# --- actions ---

_FULLY = r"(?:completely|fully|entirely|totally|thoroughly|all\s+the\s+way|to\s+room[\s-]+temp\w*)"
_SOFTLY = r"gent\w+|careful\w*|lightly|softly|slowly|delicate\w*|fold\w*"


def _gently(verbs: str) -> str:
    return rf"(?:gent(?:ly|le)|carefully)\s+(?:(?:and|but)\s+\w+\s+)?(?:{verbs})\w*|(?:{verbs})\w*(?:\s+[a-z-]+){{0,6}}\s+(?:gently|carefully)"


# (as the old step says it, what says the same, and for how it is done: the action that must still be there, else that is what is gone)
_ACTIONS = {name: (re.compile(rf"\b(?:{said})\b"), re.compile(rf"\b(?:{same})\b"), there and re.compile(rf"\b(?:{there})\b")) for name, said, same, there in (
    ("sift", r"sift(?:ed|ing)?", r"sift\w*|siev\w*|strainer", ""),
    ("fold in", r"fold(?:ed|ing)?(?:\s+[a-z-]+){0,6}?\s+(?:in(?!\s+(?:half|thirds|quarters))|into|together)", r"fold\w*|(?:gently|lightly|carefully)\s+(?:stir|mix|combine|blend)\w*|(?:stir|mix|combine|blend)\w*(?:\s+[a-z-]+){0,6}\s+(?:gently|lightly|carefully)", ""),
    ("drain", r"drain(?:ed|ing)?|strain(?:ed|ing)?", r"drain\w*|strain\w*|siev\w*|colander|(?:pour|tip|spoon)\w*\s+(?:off|out|away)|discard\w*|squeez\w*", ""),
    ("knead", r"knead(?:ed|ing)?", r"knead\w*|work\s+the\s+dough", ""),
    ("stir gently", _gently("stir|mix"), _SOFTLY, r"(?:stir|mix|combin|blend|whisk|beat)(?:e|ed|ing|s|es)?"),
    ("simmer gently", _gently("simmer|boil"), _SOFTLY + r"|low|bare(?:ly)?|small\s+bubbles", r"(?:simmer|boil)\w*"),
    ("press gently", _gently("press|pat|push|flatten"), _SOFTLY, r"(?:press|pat|push|flatten)(?:ed|es|s|ing|ting)?"),
    ("cool completely", rf"cool(?:ed|ing|s)?(?:\s+(?!until|before|and|then|or)[a-z-]+){{0,6}}?\s+{_FULLY}|{_FULLY}\s+cool(?:ed)?",
     rf"cool\w*[^.;]{{0,60}}\b{_FULLY}|{_FULLY}\s+(?:cool|cold)\w*|(?:stone[\s-]+)?cold|(?:at|reach\w*|to)\s+room[\s-]+temp\w*|(?:no\s+longer|not)\s+warm", r"cool(?:ed|s)?|cooling(?!\s+rack)"))}

# --- when, and in what parts ---

_N = r"(?:\d+|two|three|four|five|six|several|a\s+few|few|a\s+couple(?:\s+of)?)"
_MEASURE = r"(?:(?:heap\w+\s+|large\s+|small\s+)?(?:table|tea)?spoon(?:ful)?|tbsp|tsp|cup(?:ful)?|half[\s-]cup|handful|ladle(?:ful)?|knob|splash|bit|little|drop|pinch|third|half|quarter)s?"
_PIECE_BY_PIECE = "|".join(rf"{w}\s+by\s+{w}" for w in "one two three little bit piece spoon spoonful tablespoon drop cup ladle handful slice sheet layer".split())
_PARTS = rf"in\s+(?:about\s+)?(?:(?:{_N}\s+(?:or|to)\s+)?{_N}|small|equal|separate)(?:\s+(?:equal|small|separate))?\s+(?:additions?|parts?|portions?|increments?|goes|stages|amounts?|batch(?:es)?|rounds?|lots|handfuls)"
_AHEAD_WORK = r"(?:ma[dk]e|making|prepar(?:e|ed|ing)|prepped|prep|done|cook(?:ed)?|bak(?:e|ed)|assembled?|mix(?:ed)?|chop(?:ped)?|cut|shaped?|chill(?:ed)?|frozen?|freeze|soak(?:ed)?)"
_ADDING = re.compile(r"\b(?:add|pour|stir|whisk|beat|mix|incorporat|drizzl|sprinkl|blend|fold|work|knead|ladl|alternat|stream|put|combin|sift|toss)\w*")
# As _ACTIONS: (as the old step says it, what says the same). Rather too much in the second one: an alarm for nothing is worse.
_HOW = {name: (re.compile(rf"\b(?:{said})\b"), re.compile(rf"\b(?:{same})\b")) for name, said, same in (
    ("ahead", rf"in\s+advance|ahead\s+of\s+time|beforehand|(?:days?|hours?|weeks?|months?)\s+ahead|{_AHEAD_WORK}(?:\s+[a-z-]+){{0,4}}\s+(?<!go )(?<!going )(?<!straight )ahead(?!\s+(?:and|of|with))|the\s+(?:day|night|evening)\s+before",
     r"in\s+advance|ahead\s+of\s+time|(?<!go )(?<!going )(?<!straight )ahead(?!\s+(?:and|with))|beforehand|(?:days?|hours?|weeks?|months?|nights?|evenings?|minutes?|morning)\s+(?:before|early|earlier|prior)|early|earlier|previous(?:ly)?|overnight|prior|already"
     rf"|{_AHEAD_WORK}(?:\s+(?!and\b|then\b|it\b)[a-z-]+){{0,4}}\s+first\b|first,?\s+(?:you\s+)?{_AHEAD_WORK}"
     r"|before\s+(?:you\s+)?(?:need|start|begin|cook|serv|bak|us)\w*|until\s+(?:you\s+)?(?:need|ready|serv|us)\w*|for\s+later|keeps|keep(?:\s+[a-z]+){0,3}\s+(?:in|chilled|refrigerated|covered|until|for)|stor(?:e|ed|es)|come\s+to\s+room|soft\w*"),
    ("little by little", rf"(?:an?|one)\s+{_MEASURE}(?:\s+(?:of\s+)?(?:the\s+)?(?!one\b)[a-z]+)?\s+at\s+a\s+time|little\s+by\s+little|bit\s+by\s+bit|(?:spoon(?:ful)?|drop)\s+by\s+(?:spoon(?:ful)?|drop)|gradual(?:ly)?|{_PARTS}",
     rf"at\s+a\s+time|{_PIECE_BY_PIECE}|gradual(?:ly)?|slow(?:ly)?|drizzl\w*|trickl\w*|dribbl\w*|streams?|{_PARTS}|batch(?:es)?|additions?|increments?|portions?|stages|handfuls|spoonfuls"
     r"|(?:after|between|before)\s+(?:adding|each|every|the\s+next)|each\s+time|the\s+next|by\s+the\s+[a-z]*(?:spoon|ladle|cup|hand)\w*|repeat\w*|little\s+(?:more|bits?)|(?:add|with)\s+more|small\s+(?:amounts?|bits)|alternat\w*|(?:the\s+)?(?:rest|remaining|remainder)|(?:a\s+)?(?:third|half|quarter)\s+of"),
    ("one at a time", rf"(?:one|1)(?:\s+(?!{_MEASURE}\b)[a-z]+){{0,2}}\s+at\s+a\s+time|one\s+by\s+one|one\s+after\s+(?:the\s+other|another)",
     rf"(?:one|1)(?:\s+[a-z]+){{0,2}}\s+at\s+a\s+time|{_PIECE_BY_PIECE}|one\s+after|each|every|individual(?:ly)?|singl[ey]|separate(?:ly)?|in\s+turn|others|(?:second|next|other|another|last)(?:\s+(?:eggs?|yolks?|ones?|pieces?|half|sheets?|slices?))|one[\s,]+then|the\s+first"),
    ("in batches", rf"(?:in|into)\s+(?:{_N}\s+|small\s+|smaller\s+|separate\s+)?batches|batch\s+by\s+batch|{_N}(?:\s+[a-z]+)?\s+at\s+a\s+time",
     rf"batch(?:es)?|at\s+a\s+time|{_PARTS}|crowd\w*|overcrowd\w*|overlap\w*|portions?|rounds|repeat\w*|in\s+turns?|one\s+(?:by|after)|(?:the\s+)?(?:rest|remaining|remainder|others?)|half\s+of|gradual(?:ly)?|{_PIECE_BY_PIECE}|each\s+(?:time|half|lot)|handfuls|the\s+next|by\s+the\s+[a-z]*(?:spoon|ladle|cup|hand)\w*"))}


def _how_lost(k: int, old: list[str], new: list[str], mine: str, heads: frozenset[str]) -> list[str]:
    """"Add the milk a little at a time" that is just "add the milk" now. ``mine``: the new steps made of old step ``k``."""
    out, everywhere, before = [], "\n".join(new), "\n".join(old)
    for name, (said, same) in _HOW.items():
        if same.search(mine) or len(same.findall(everywhere)) >= len(same.findall(before)):
            continue
        for sentence in _SENTENCE.split(old[k]):
            if not (written := said.search(sentence)) or name == "ahead" and "preheat" in sentence:  # that is always before
                continue
            if written[0].startswith("gradual") and not _ADDING.search(sentence):  # "gradually bring to a boil"
                continue
            words = set(map(_one, _WORD.findall(sentence)))
            about = words & heads or {w for w in words if len(w) > 3 and w not in _STOP and not said.search(w)}
            if not any(same.search(s) and about & set(map(_one, _WORD.findall(s))) for s in _SENTENCE.split(everywhere)):
                out.append(f"detail lost: {written[0]}")
                break
    return out


# --- how far a sign of doneness goes ---

_SIGNS = {name: rf"(?:{words})" for name, words in (
    ("golden", r"golden(?:[\s-]+brown(?:ed)?)?(?!\s+(?:raisins?|syrup|sugar|caster|potato\w*|delicious|beets?))|brown(?:ed|ing|s)?(?!\s+(?:sugars?|rice|lentils?|bread|eggs?|mustard|paper|parchment|sauce|gravy|butter))"),
    ("set", r"set(?!\s+(?:aside|the|an?|up|over|to|it|them|on|your|for|out|at|in(?!\s+the\s+(?:middle|cent(?:er|re))))\b)"),
    ("firm", r"firm"), ("tender", r"tender"), ("crisp", r"crisp(?:y|ed|s)?(?![\s-]+tender)"), ("melted", r"melt(?:ed|s|ing)?"), ("thick", r"thick(?:en(?:ed|s|ing)?)?"),
    ("soft", r"soft(?:en(?:ed|s|ing)?)?"), ("wilted", r"wilt(?:ed|s|ing)?"), ("translucent", r"translucent"),
    ("combined", r"combined?|incorporated|mixed|blended|moistened"))}
_LEVELS = (("just", r"(?<!not )just|only\s+just|barely|(?:begin|start)(?:s|ning|ing)?|began|started|crisp(?=[\s-]+tender)"),
           ("almost", r"almost|nearly|not\s+quite"),
           ("lightly", r"light|lightly|slightly|pale"),
           ("deep", r"deep|deeply|dark|richly|very|well(?=[\s-]+brown)"))
_BETWEEN = r"(?:[\s-]+(?:to|be|turn(?:s|ing)?|get(?:s|ting)?|become|becoming|becomes|until|till|it|they|is|are|a|the|very|and|light|lightly|begin(?:s|ning)?|start(?:s|ing)?)){0,5}[\s-]+"
_FAR = {sign: [(level, re.compile(rf"\b(?:{words}){_BETWEEN}{pattern}\b")) for level, words in _LEVELS] for sign, pattern in _SIGNS.items()}
_SIGN = {sign: re.compile(rf"\b{pattern}\b") for sign, pattern in _SIGNS.items()}
_JUST_IT = re.compile(r"just\s+[a-z]+$")
_SIMPLY = re.compile(r"(?:^|[.!?;,:]\s*|\b(?:and|then|can|or|to|you|now)\s+)$")  # "just brown the beef" is not "just brown"
_NOT_TOO_MUCH = re.compile(r"\bover-?\s?(?:mix|work|beat|stir|blend)\w*")


# --- a "gently" that was joined with a step that folds ---

_FOLD = re.compile(r"\bfold\w*")
_GENTLE_FOLD = re.compile(r"\b(?:gently|lightly|carefully|slowly)\s+fold\w*|\bfold\w*\s+(?:in\s+)?(?:gently|lightly|carefully|slowly)\b")
_CLAUSE = re.compile(r"(?<=[.!?;])\s+|\n+|(?:,\s*|(?<!ly)\s+)(?:(?:and|then|before|while|after)\s+)*(?=(?:\w+ly\s+)?(?:fold|stir|mix|combin|blend|whisk|beat|add|pour)(?:e|ing|ming)?\b)")

# --- what you may leave out ---

_IF_USING = r"if\s+(?:you(?:'re|\s+are)?\s+)?(?:using|used|including|adding|use|have)(?:\s+(?:it|them|any|some|one))?"
_MAY_SKIP = re.compile(rf"\b(?P<using>{_IF_USING})\b|\b(?:if\s+(?:you\s+)?(?:like|liked|wish|want|prefer|preferred|desired|wanted)|optional(?:ly)?)\b")
_USED = re.compile(rf"([a-z]+)[\s,(]+{_IF_USING}\b(?!\s+[a-z])")  # "the sprinkles, if using": also when no ingredient line has them
_MAYBE = re.compile(r"\b(?:may|might|can|could|option|choose|needed|or\s+(?:not|leave|skip))\b")
_BEFORE_IT = re.compile(r"(?:^|\b(?:and|then|or|but|next|also)\b)[\s,:(]*$")
# "Into the batter" is where it goes, not what you may leave out. In "stir in the nuts" the "in" belongs to the verb.
_VERB_IN = "".join(rf"(?<!\b{v} )" for v in "fold stir mix beat whisk blend toss pour sprinkle spoon scatter put drizzle rub swirl spread knead".split())
_WHERE = re.compile(_VERB_IN + r"\b(?:in|on|over|to|into|onto|from|of)\s+(?:(?:the|a|an|your|each)\s+)?(?:[a-z-]+\s+){0,2}?[a-z-]+(?=\s*(?:$|[,.;:()]|(?:and|with|if|or|then)\b))")
_NO_FOOD = frozenset("""fresh freshly large small medium ground dried dry whole chopped sliced diced grated minced cold hot warm unsalted salted plain pure extra all purpose more taste
  cup cups teaspoon teaspoons tablespoon tablespoons gram grams ounce ounces pound pounds pinch can cans clove cloves piece pieces extract""".split())


def _plain(text: str) -> str:
    return (text or "").replace("’", "'").lower()


def _one(word: str) -> str:
    """"Yolks" is "yolk", "tomatoes" is "tomato", "berries" is "berry"."""
    if len(word) < 4 or word.endswith("ss"):
        return word
    return word[:-3] + "y" if word.endswith("ies") else word[:-2] if word.endswith("oes") else word[:-1] if word.endswith("s") else word


def _heads(foods: list[str]) -> frozenset[str]:
    """"Unsalted butter" is butter in a step."""
    return _FOODS | {_one(words[-1]) for f in foods if (words := _WORD.findall(_plain(f)))}


def _after(text: str) -> list[str]:
    """The next words, up to one that ends a name."""
    out: list[str] = []
    for word in re.findall(r"[a-z]+|[^\sa-z-]", text)[:5]:
        if not word.isalpha() or word in _STOP:
            break
        out.append(_one(word))
    return out


def _states(text: str, foods: frozenset[str]) -> list[tuple[str, str, str]]:
    """(state, food, as written) for "cold butter", "butter, softened" and "the butter should be at room temperature"."""
    out = []
    for sentence in _SENTENCE.split(text):
        names = [m.span() for m in _STATE_OF_A_NAME.finditer(sentence)]
        for state, (said, _) in _STATES.items():
            for m in said.finditer(sentence):
                if any(a <= m.start() < b for a, b in names):
                    continue
                after = _after(sentence[m.end():])
                found = [w for w in after if w in foods]
                if state in _DONE_BEFORE and after and (not found or _MIXED & set(after)):
                    continue  # "onions, sliced kohlrabi": it is about something else
                if not found:
                    before = _WORD.findall(sentence[:m.start()])
                    while before and before[-1] in _LINK:
                        before.pop()
                    found = [w for w in map(_one, before[-1:]) if w in foods]
                if found:
                    out.append((state, found[-1], m[0]))
    return out


def _still(state: str, food: str, text: str, foods: frozenset[str], *, here: bool) -> bool:
    """Does the new text say this state of this food? ``here``: in the steps made of the old one, where "until melted" is enough."""
    for sentence in _SENTENCE.split(text):
        there = {w for w in map(_one, _WORD.findall(sentence)) if w in foods}
        for m in _STATES[state][1].finditer(sentence):
            whose = [w for w in _after(sentence[m.end():]) if w in foods]
            if food in whose or not whose and (food in there or here and not there):
                return True
            # "room temperature butter and eggs"
            if whose and re.match(rf"[^.,;:]*\b{whose[-1]}\w*(?:,?\s+and|,)\s+(?:the\s+)?(?:\w+\s+)?{food}", sentence[m.end():]):
                return True
    return False


def _far(text: str) -> dict[str, dict[frozenset[str], str]]:
    """Sign -> how far it goes (empty = just the sign) -> as written. "Very lightly beginning to brown" is two of them."""
    out: dict[str, dict[frozenset[str], str]] = {}
    text = re.sub(r"\btender[\s-]+crisp\b", "crisp-tender", text)
    for sign, pattern in _SIGN.items():
        for m in pattern.finditer(text):
            front = text[max(m.start() - 80, 0):m.end()]
            hits = [(name, front[x.start():]) for name, found in _FAR[sign] for x in found.finditer(front)
                    if x.end() == len(front) and not (_JUST_IT.match(x[0]) and _SIMPLY.search(front[:x.start()]))]
            out.setdefault(sign, {}).setdefault(frozenset(name for name, _ in hits), max((said for _, said in hits), key=len, default=m[0]))
    if _NOT_TOO_MUCH.search(text):
        out.setdefault("combined", {}).setdefault(frozenset(("just",)), "overmix")
    return out


# "Using a mixer if you like", "if you like, use your hands to mix the butter": that is about a tool, not about a food.
_TOOL_BEFORE = re.compile(r"\bus(?:e|ing)\b([^,.;:]*)[\s,(]*$")
_TOOL_AFTER = re.compile(r"[\s,]*(?:you\s+(?:can|may|could)\s+)?us(?:e|ing)\b([^,.;:]*?)(?=\s+(?:to|and|for|when|while)\b|[,.;:]|$)")


def _names(text: str, known: frozenset[str]) -> list[str]:
    return [w for w in map(_one, _WORD.findall(text)) if w in known]


def _may_skip(text: str, known: frozenset[str]) -> list[tuple[str, bool, str, set[str]]]:
    """(food, is it only about that one, as written, all foods it can be about) for "the milk, and vanilla if using" and "if you like, add nuts"."""
    out = []
    for sentence in _SENTENCE.split(text.replace("pepper and salt", "salt and pepper")):
        end = 0  # what stands before one of them is not about the next one
        for m in _MAY_SKIP.finditer(sentence):
            front, back = sentence[end:m.start()], sentence[m.end():]
            of_it = (m["using"] or m[0] == "optional") and re.match(r"\s+(?!(?:to|and|or|then|in|on|for|with)\b)[a-z]", back)  # "if using raisins"
            first = of_it or _BEFORE_IT.search(front)
            side = re.split(r"[,.;:)]", back)[0] if of_it else back if first else front
            tool = not m["using"] and (_TOOL_AFTER.match(side) if first else _TOOL_BEFORE.search(side))
            if not (tool and not _names(tool[1], known)) and (found := _names(_WHERE.sub(" ", side), known)):
                out.append((found[0 if first and not of_it else -1], bool(m["using"]) and not front.rstrip().endswith(","), m[0], set(_names(side, known))))
            end = m.end()
    return out


def _shorter_name(food: str, old: str, new: str, known: frozenset[str]) -> bool:
    """"The parmesan cheese, if desired" may become "the parmesan, if desired", and "vanilla extract" just "the extract"."""
    def words(text: str) -> list[str]:
        return [_one(w) if w[0].isalpha() else w for w in re.findall(r"[a-z]+(?:-[a-z]+)*|[^\sa-z]", text)]

    parts, there = known | {"extract"}, set()
    for sentence in _SENTENCE.split(old):
        row = words(sentence)
        for n, w in enumerate(row):
            if w == food and _MAY_SKIP.search(sentence):
                there |= {x for x in row[n + 1:n + 2] if x in parts} | {x for x in row[max(n - 1, 0):n] if x[0].isalpha() and len(x) > 2 and x not in _NO_FOOD | _STOP}
    for m in (m for s in _SENTENCE.split(new) for m in _MAY_SKIP.finditer(s)):
        row = words(m.string[:m.start()])
        while row and not row[-1][0].isalpha():
            row.pop()
        row, at = (row, [len(row) - 1]) if row else (rest := words(m.string[m.end():]), range(len(rest)))
        if any(row[n] in there and not (n and row[n - 1] not in there | {food} and (row[n - 1] in known or row[n] == "extract" and row[n - 1] not in _STOP)) for n in at):  # not "the almond extract, if using"
            return True
    return False


def _skips_lost(old: list[str], new: list[str], sources: list[list[int]], foods: list[str]) -> list[str]:
    """An "if using" or "if you like" that is gone from its food, or is about another one now."""
    known = frozenset({_one(w) for f in foods for w in _WORD.findall(_plain(f)) if len(w) > 2 and w not in _NO_FOOD | _STOP}) | _FOODS
    known |= {_one(m[1]) for t in old for s in _SENTENCE.split(t) for m in _USED.finditer(_WHERE.sub(" ", s)) if len(m[1]) > 2 and m[1] not in _NO_FOOD | _STOP}
    was = [_may_skip(t, known) for t in old]
    if not (before := sum(was, [])):
        return []
    now = [_may_skip(t, known) for t in new]
    after = sum(now, [])

    def maybe(text: str) -> set[str]:
        return {f for s in _SENTENCE.split(text) if _MAYBE.search(s) for f in _names(s, known)}

    out = []
    for k, step in enumerate(was):
        mine = [n for n, of in enumerate(sources) if k in of]
        if not mine or any(new[n] == old[k] for n in mine):
            continue
        for food, only, said, _ in step:
            def same(x: tuple) -> bool:
                return food == x[0] or food in x[3] and not (only and x[1])

            if any(same(x) for n in mine for x in now[n]) or any(food in maybe(new[n]) for n in mine) or sum(map(same, after)) >= sum(x[0] == food for x in before):
                continue
            # "If using frozen corn, cook longer" may become "for frozen corn"
            if re.match(_IF_USING, said) and re.search(rf"\b{said}\s+[a-z]", old[k]) and any(re.search(rf"\b(?:for|with|when|unless)\s+(?:[a-z-]+\s+){{0,3}}{food}", new[n]) for n in mine):
                continue
            if any(_shorter_name(food, old[k], new[n], known) for n in mine):
                continue
            out.append(f"detail lost: {food} {said}")
    could = {f for x in before for f in ({x[0]} if x[1] else x[3])}.union(*map(maybe, old))
    named = set(_names("\n".join(old), known)) - could
    return out + [f"optional wording moved: “{said}” is about “{food}” now" for text, step in zip(new, now) if text not in old for food, _, said, _ in step if food in named]


def lost(old_texts: list[str], new_texts: list[str], sources: list[list[int]], foods: list[str], lines: list[str] = ()) -> list[str]:
    """What is wrong. ``sources``: for each new step the old ones (from 0) it is made of. ``foods``: the names of the ingredients.
    ``lines``: all that the ingredient lines say, so "beaten" that stands there is not lost."""
    old, new, heads = [_plain(t) for t in old_texts], [_plain(t) for t in new_texts], _heads(foods)
    everywhere, before, named = "\n".join(new), "\n".join(old), [_plain(f) for f in foods]
    listed = [(line, set(map(_one, _WORD.findall(line)))) for line in map(_plain, [*foods, *lines])]
    out = []
    for k, text in enumerate(old):
        mine = "\n".join(t for t, of in zip(new, sources) if k in of)
        if not mine or mine == text:
            continue
        for state, food, said in _states(text, heads):
            if (food in map(_one, _WORD.findall(mine)) and not _still(state, food, mine, heads, here=True) and not _still(state, food, everywhere, heads, here=False)
                    and not any(said in f and food in map(_one, _WORD.findall(f)) for f in named)  # frozen peas are called that
                    and not (state in _DONE_BEFORE and any(food in words and _STATES[state][1].search(line) for line, words in listed))):
                out.append(f"detail lost: {said} {food}")
        for action, (said, same, there) in _ACTIONS.items():
            if len(same.findall(_GENTLE_FOLD.sub("fold", everywhere))) >= len(same.findall(_GENTLE_FOLD.sub("fold", before))):  # it went to another step: "then tip it into a colander"
                continue
            for sentence in _SENTENCE.split(text):
                here, parts = mine, _SENTENCE.split(everywhere)
                together = {j for of in sources if k in of for j in of if 0 <= j < len(old)}
                if action == "stir gently" and any(_FOLD.search(s) for j in together for s in _SENTENCE.split(old[j]) if s != sentence):
                    # The folding was there already: it does not say that the stirring is gentle.
                    here, parts = "\n".join(c for c in _CLAUSE.split(mine) if not _FOLD.search(c)), _CLAUSE.split(everywhere)
                if same.search(here) or not (written := said.search(sentence)) or there and not there.search(mine):
                    continue
                words = set(map(_one, _WORD.findall(sentence)))
                about = words & heads or {w for w in words if len(w) > 3 and not said.search(w)}
                if not any(same.search(s) and about & set(map(_one, _WORD.findall(s))) for s in parts):
                    out.append(f"detail lost: {written[0] if there else action}")
        out += _how_lost(k, old, new, mine, heads)
        was, now = _far(text), _far(mine)
        for sign, levels in was.items():
            has = now.get(sign)
            if not has:
                continue
            for far, said in levels.items():
                if far and not any(far & x for x in has) and (sign != "combined" or "just" in far):
                    out.append(f"sign of doneness changed: “{said}” became “{next(iter(has.values()))}”")
            if sign != "combined" and not any(levels):
                out += [f"sign of doneness changed: “{next(iter(levels.values()))}” became “{said}”" for far, said in has.items() if far]
    return list(dict.fromkeys(out + _skips_lost(old, new, sources, foods)))
