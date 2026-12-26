"""What a step says not to do, read the same way for the clearer steps and for the easy copies.

"Add the sugar" may not become "Do not add the sugar", and "Do not stir. Add the milk." not "Stir. Do not add the milk.": the
number of nots says nothing about that. So each "not" is read with the words that it is about, and the new text must have the
same ones. Too strict is fine: the AI is asked again, and after that the recipe keeps its own words. English; for German only
the number of nots counts, and other languages are not read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .easy_words import _VERBS

# These say nothing about what not to do: "whether or not", "don't forget to add". "No more than 10 minutes" is read with the amounts.
_SAYS_NOTHING = re.compile(
    r"\b(?:whether\s+or\s+not|or\s+not|not\s+(?:only|just)|(?:do\s+not|don't|never)\s+(?:forget|worry|be\s+(?:afraid|shy|scared))(?:\s+to)?|"
    r"(?:no|not)\s+(?:more|less|fewer|longer|later|shorter|higher|lower|over)\s+than|not\s+over(?=\s+\d)|(?:not|never|\w+n't)\s+(?:exceed|go\s+over)|no[\s-]+(?:bake|knead|stick|boil)\b|no\.?\s*\d+)", re.I)
_NEED = r"no\s+need|(?:do|does|did)(?:\s+not|n't)\s+(?:need|have)(?=\s+to\b)|(?:not|isn't|aren't)\s+(?:necessary|needed|required)|needn't|unnecessary"
_BAN = r"(?:do|must|should|may|can|could)\s+not|don't|mustn't|shouldn't|can't|cannot|never"
_OTHER = (r"without|avoid(?:ing)?|no\s+longer|instead\s+of|rather\s+than|refrain(?:ing)?\s+from|omit(?:ting)?|skip(?:ping)?|leave\s+out(?=\s+(?!(?:at|on|in|for|to|until|overnight|of)\b)\w)|"
          r"(?:keep|prevent|stop)(?:ing|ping)?\s+(?:[\w']+\s+){1,3}?from(?=\s+\w+ing\b)|\w+n't|neither|nor|not|no")
_NOT = re.compile(rf"\b(?:(?P<need>{_NEED})|(?P<ban>{_BAN})|(?:{_OTHER}))\b", re.I)
# "Do not", said to the cook. "So they do not burn and serve" is not.
_TO_YOU = re.compile(r"(?:^|[,.;:!?()]\s*|\b(?:and|but|then|you|please|also|just|so|to|or)\s+|ly\s+)$", re.I)
_END = re.compile(r"[.!?;:()\n]|\s[-–—]\s|\b(?P<when>before|after|unless)\b|\b(?:but|then|until|till|while|if|when|whenever|once|because|since|so|as)\b|"
                  r"\bor\s+(?:else\b|(?:it|they|you|(?:the|your)\s+\w+)(?:\s+(?:will|may|might|can|could)\b|'ll\b))", re.I)
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
_THE = frozenset("the a an any your more some this that these those".split())
_FOR_TIME = re.compile(r"\bfor\s+(?:(?:about|another|at\s+least|the)\s+)*\d[\d\s./½¼¾-]*(?:(?:to|or)\s+\d+\s+)?(?:more\s+)?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b", re.I)
_POINTS = frozenset("it them this that these those they".split())
_SMALL = _POINTS | frozenset("""a an the and or nor of in on at for with to into onto from by is are was were be been being its your you use using well up over out let lets
    letting allow allowing make making sure any all careful do does will would so as very""".split())
_HOW_MUCH = frozenset("too yet completely fully entirely totally quite much only immediately again more first".split())
_ACTIONS = frozenset({*_VERBS, "mix", "heat", "warm", "toast", "steam", "brown", "burn", "stick", "boil", "rinse", "wash", "salt", "open", "touch"})
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_NICHT = re.compile(r"\b(?:nicht|kein\w*|nie|niemals|ohne|weder)\b", re.I)
# Words that warn without a "not".
_WARNS = {"careful": r"\b(?:careful|cautio(?:n|us)|warning|danger(?:ous)?|beware|take\s+care)\b", "burn": r"\bburn(?:s|t|ed|ing)?\b", "gloves": r"\bgloves?\b",
          "allergy": r"\ballerg\w*", "poisonous": r"\b(?:poison\w*|toxic)\b"}


def root(word: str) -> str:
    """"stirring", "stirred" and "stirs" are "stir"."""
    word = re.sub(r"ie[sd]$", "y", word) if len(word) > 4 else word
    for end in ("ing", "ed", "es", "s", "e"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[:-len(end)]
            break
    return re.sub(r"([^aeiou])\1$", r"\1", word)


_DO = frozenset(root(v) for v in _ACTIONS)


def _roots(text: str) -> set[str]:
    return {root(w) for w in _WORD.findall(text.lower()) if w not in _SMALL}


def _things(text: str) -> frozenset:
    """What it is done to: "add the salt" is about salt, although "salt" can be something to do as well."""
    words, action = _WORD.findall(text.lower()), False
    out = set()
    for n, word in enumerate(words):
        if word in _SMALL or word in _HOW_MUCH:
            continue
        if not action and root(word) in _DO and not (n and words[n - 1] in _THE):
            action = True
        else:
            out.add(root(word))
    return frozenset(out)


@dataclass(frozen=True)
class Not:
    said: str  # as written
    need: bool  # "no need to peel" is not "do not peel"
    words: frozenset  # what it is about
    how: frozenset  # "too", "yet"
    points: bool  # "it"
    when: str  # "before", "after", "unless"
    around: frozenset  # the words of the sentence
    things: frozenset = frozenset()  # what it is done to
    beside: frozenset = frozenset()  # the words of the sentence that no "not" is about

    @property
    def does(self) -> frozenset:
        return self.words & _DO


def _clean(text: str) -> str:
    return _SAYS_NOTHING.sub(" ", (text or "").replace("’", "'").replace("‘", "'"))


def _about(sentence: str, m: re.Match, stop: int) -> tuple[list[str], str]:
    """The words after a "not" that it is about, in parts ("cover", "stir the rice"), and "before" or the like behind them."""
    rest = sentence[m.end():stop]
    end = _END.search(rest)
    rest, when = rest[:end.start()] if end else rest, (end.group("when") or "").lower() if end else ""
    ban = m.group("ban") and _TO_YOU.search(sentence[:m.start()])
    if "," in rest and not (ban and re.search(r",.*\b(?:or|nor)\b", rest)):  # "do not stir, shake or lift it"
        first = next((x for x in rest.split(",") if x.strip()), "")
        rest, when = first, when if first == rest.split(",")[-1] else ""
    if not ban:
        for a in re.finditer(r"\band\s+(?:\w+ly\s+)?(\w+)", rest, re.I):
            if a[1].lower() in _ACTIONS:  # "until no longer pink and add the wine"
                rest, when = rest[:a.start()], ""
                break
    parts: list[str] = []
    for part in re.split(r",\s*(?:or\s+|nor\s+)?|\b(?:or|nor)\b", rest, flags=re.I):
        if parts and not _roots(part) & _DO:
            parts[-1] += f" {part}"  # "do not add salt or pepper"
        elif part.strip():
            parts.append(part)
    return parts, when


def read(text: str) -> tuple[list[Not], set[str]]:
    """(every "not", what the text says to do apart from those)."""
    out: list[Not] = []
    does: set[str] = set()
    for sentence in _SENTENCE.split(_clean(text)):
        found = list(_NOT.finditer(sentence))
        around = frozenset(_roots(sentence))
        plain, here = sentence, []
        for n, m in enumerate(found):
            parts, when = _about(sentence, m, found[n + 1].start() if n + 1 < len(found) else len(sentence))
            if not parts:  # "peeling is not necessary"
                parts = [re.split(r"[,;:()]", sentence[found[n - 1].end() if n else 0:m.start()])[-1]]
            for part in parts:
                every = _WORD.findall(part.lower())
                if at := re.compile(r"[\W\d_]+(?:(?:or|nor)[\W\d_]+)?".join(map(re.escape, every)), re.I).search(sentence, m.end() if part in sentence[m.end():] else 0):
                    plain = plain[:at.start()] + " " * (at.end() - at.start()) + plain[at.end():]
                about = _FOR_TIME.sub(" ", part)  # how long is compared with the other times
                here.append(Not(f"{m[0]} {' '.join(part.split())}".strip(), bool(m.group("need")), frozenset(_roots(about) - _HOW_MUCH), frozenset(every) & _HOW_MUCH,
                                bool(_POINTS & set(every)), when, around, _things(about)))
        out += [replace(x, beside=frozenset(_roots(plain))) for x in here]
        does |= _roots(plain) & _DO
    return out, does


def _same(a: Not, b: Not) -> bool:
    """Do both forbid the same? "Do not stir it", "without stirring the sauce"."""
    if a.need != b.need or a.how != b.how or a.does != b.does or not (a.words & b.words or a.words == b.words):
        return False
    if any(x.when and root(x.when) not in y.around for x, y in ((a, b), (b, a))):
        return False
    if a.things and b.things and a.things != b.things and any(x.things <= y.beside for x, y in ((a, b), (b, a))):
        return False  # "add the cream, not the cream cheese": the other way round
    return all(x.words <= y.around or y.points or not y.things for x, y in ((a, b), (b, a)))


def compare(old: str, new: str) -> tuple[list[str], list[str]]:
    """(what the new text lost, what it added) of what may not be done. Both empty: it forbids the same things."""
    (was, did), (now, does) = read(old), read(new)
    lost = [f"\"{x.said}\"" for x in was if not any(_same(x, y) for y in now)]
    added = [f"\"{x.said}\"" for x in now if not any(_same(y, x) for y in was)]
    forbidden, forbids = ({w for x in some for w in x.does} for some in (was, now))
    if not lost and (forbidden & does) - did:  # "Do not stir. Stir."
        lost.append(f"it now says to do what may not be done ({', '.join(sorted((forbidden & does) - did))})")
    if not added and (forbids & did) - does:
        added.append(f"it no longer says to do something ({', '.join(sorted((forbids & did) - does))})")
    before, after = (len(_NICHT.findall(x or "")) for x in (old, new))
    return lost + ["\"nicht\""] * (after < before), added + ["\"nicht\""] * (after > before)


def warning_words(text: str) -> set[str]:
    return {name for name, pattern in _WARNS.items() if re.search(pattern, text or "", re.I)}
