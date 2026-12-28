"""Is a step already short and clear? Then clearer steps leave its words alone (CLEANUP_KEEP_CLEAR).

Rules only, for English. Clear is a step of a few short sentences that each start with something to do ("Add the garlic") or a normal
lead-in ("In a large bowl, whisk ..."), end properly, and show no sign of a messy one. When it is not certain, the step is not clear:
then the AI may improve it, as it always could.
"""

from __future__ import annotations

import re

from .easy_words import _ALSO_NOUNS, _HOW, _VERB, _VERBS, sentences

MOST_SENTENCES = 3
MOST_WORDS = 20  # of one sentence
MOST_WORDS_IN_ALL = 34
MOST_LETTERS = 300
MOST_ACTIONS = 3  # in one sentence

# What easy_words does not need, because it never starts a new action there.
_MORE_VERBS = "|".join("""allow use substitute microwave position place cool season form line slice brush toast salt mix heat warm top open close drop dab sprinkle spritz
    grill smear smoke soften start steam roll plate coat brown butter flour oil rest set shape spoon spray finely roughly keep try repeat remember""".split())
_DO = rf"{_HOW}(?:{_VERB}|(?:{_MORE_VERBS})(?=\s+\w|\s*,|[.!]?$)|(?:do\s+not|don't|never)\s+\w+)"
_STARTS = re.compile(_DO, re.I)
_LEAD = re.compile(rf"(?:meanwhile|(?:in|on|with|using|for|to|at|after|before|when|while|once|if|as|instead\s+of|working\s+in|over|just\s+before)\s[^,]+),\s+(?:then\s+)?{_DO}", re.I)
_ACTION = re.compile(rf"(?:^|,\s*(?:and\s+|then\s+|or\s+)*|\b(?:and|then|or)\s+){_DO}", re.I)
_AND_ACTION = re.compile(rf"\b(?:and|then)\s+{_DO}", re.I)
_ENDS = re.compile(r"[^\W_][)\"”°]*[.!]\)?$")

_CERTAIN = "|".join(v for v in _VERBS if v not in {*_ALSO_NOUNS, "cook", "cover", "cut", "dip", "finish", "grate", "leave", "let", "press", "reserve", "return", "roast", "score", "season", "stack", "stir", "take", "taste", "use", "wrap"})
_MESSY = [re.compile(pattern, re.I) for pattern in (
    # filler, and talking about it in place of saying what to do
    r"\b(?:go(?:ing)?\s+ahead|basically|gonna|wanna|gotta|kinda|actually|really|literally|simply\s+just|kind\s+of|sort\s+of|a\s+bunch|all\s+up|or\s+whatever|you\s+know|of\s+course|by\s+now|yes|fun|enjoy\s+your)\b",
    r"^(?:so|now|ok|okay|well|alright|right|basically|next|then|after\s+that|and|but|just|also|again|yes)\b",
    r"\b(?:i|i'm|i've|i'd|my|me|we|we're|our|let's|us)\b",
    r"\b(?<!if\s)(?<!when\s)(?<!until\s)(?<!as\s)(?<!once\s)(?<!while\s)you\b|\byou(?:'re|'ll|'ve|'d|\s+(?:want|need|have)\s+to)\b",
    r"\b(?:make\s+sure\s+(?:that\s+)?(?:you|to)|remember|don't\s+forget|do\s+not\s+forget|be\s+sure|needs?\s+to|because|otherwise)\b",
    # not written with care
    r"\b(?:dont|doesnt|didnt|wont|cant|isnt|arent|wouldnt|shouldnt|youre|youll|thats|lets|theyre|untill|til|thru|alot|seperate|definately|abit)\b",
    r"\bits\s+(?:a|an|the|not|too|very|all|so|time|done|ready|best|hot|cold|warm|cool|cooked|baked|golden|brown|soft|tender|smooth|thick|nice|good|ok|okay|important|easier|still|just)\b",
    r"\b(\w+),?\s+\1\b", r"[@&+=<>#*_|~\[\]{}?:\\\n\t]|\.\.|…|!.*!|://|www\.|\bw/", r"\s[,.;]|,(?:,|[^\W\d_])", r"[^\W\d_][.!][^\W\d_]",
    # work that is told too late
    r"\b(?:which|that|who|these|those|this|should|must)\b[^.]*\b(?:have|has|had|should|been|before|earlier|already)\b", r"\b(?:earlier|already|previously|beforehand|after\s+which|(?:have|has|had)\s+(?:been|\w+ed))\b", r"\bfirst[.!]",
    r",\s+(?:it|they|this|that|some|which)\s+(?:\w+\s+)?(?:will|is|are|has|have|should|needs?|likes?)\b", r"\d[.!]$", r"\b(?:the\s+ones?|(?:everything|anything)\s+else|and\s+also|(?:little\s+)?bit|see\s+that)\b",
    r"(?:^|\b(?:and|then)\s|,\s)(\w+)\s+the\b[^.]*(?:\b(?:and|then)\s|,\s)\1\s+(?:the|it|them|again)\b",
    # two sentences without a point between them: "drain it and put it back", "350°F Grease a pan"
    rf"(?<![,;.!])\s(?<!\band\s)(?<!\bthen\s)(?<!\bto\s)(?<!\bor\s)(?<!\bnot\s)(?<!n't\s)(?<!\bbut\s)(?<!ly\s)(?<!\bnever\s)(?<!\blet\s)(?<!\bit\s)(?<!\bthem\s)(?<!\bjust\s)(?<!\byou\s)(?<!\bwill\s)(?<!\bcan\s)(?:{_CERTAIN})\s+(?:the|it|them|a|an)\b",
    r"(?<![,;.!])\s(?<!\band\s)(?<!\bthen\s)(?<!\bto\s)(?<!\bor\s)(?<!\bnot\s)(?<!n't\s)(?<!ly\s)(?<!\bnever\s)(?<!\byou\s)(?:add|pour|remove|combine|preheat|discard|bake)\s+\w",
)]
_CAPITAL_INSIDE = re.compile(rf"[^\W_][°)\"”]*\s+(?:{'|'.join(v.capitalize() for v in [*_VERBS, *_ALSO_NOUNS, 'use'])})\b")
_SMALL_START = re.compile(r"[.!]\s+[a-zà-ÿ]")
_SHOUTS = re.compile(r"\b[A-Z]{3,}\s+[A-Z]{2,}\b")
# Some other languages also start a step with "Combine" or "Reduce".
_NOT_ENGLISH = re.compile(r"\b(?:la|le|les|el|los|las|der|die|das|den|und|et|du|des|con|avec|mit|di|il|een|het|og|och|y|por|para|en)\b", re.I)


def is_clear(text: str) -> bool:
    """May this step stay as it is? False when it is not certain."""
    text = (text or "").strip().replace("’", "'")
    if not text or len(text) > MOST_LETTERS or not text[0].isupper() or not _ENDS.search(text) or text.count("(") != text.count(")"):
        return False
    if any(p.search(text) for p in _MESSY) or _CAPITAL_INSIDE.search(text) or _SHOUTS.search(text) or _SMALL_START.search(text) or _NOT_ENGLISH.search(text):
        return False
    said = sentences(text)
    return len(said) <= MOST_SENTENCES and 2 <= len(text.split()) <= MOST_WORDS_IN_ALL and all(map(_clear_sentence, said))


def _clear_sentence(said: str) -> bool:
    return (len(said.split()) <= MOST_WORDS and bool(_STARTS.match(said) or _LEAD.match(said))
            and len(_ACTION.findall(said)) <= MOST_ACTIONS and len(_AND_ACTION.findall(said)) < MOST_ACTIONS)


# Words that point at another step: such a step only reads well behind the ones it stood behind.
_POINTS = re.compile(r"\b(?:remaining|remainder|rest\s+of|reserved?|other|again|back|same|it|its|them|they|this|these|that|those|both|half|more|another|mixture|"
                     r"meanwhile|then|still|now|next|return|repeat)\b", re.I)


def points_back(text: str) -> bool:
    return bool(_POINTS.search(text or ""))
