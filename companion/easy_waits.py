"""Is a step of a recipe nothing but a wait, and is the cook free the whole time? For the breaks in an easy copy (``easy_notes.py``).

A wrong "you can sit down" ruins food or leaves something hot alone, a missing one costs nothing. So there is no list of what must not be
in a step, which would never end. It is the other way round: every word of the sentence has to be understood, as what waits, where, how
long, until when or under what cover. One word left over, and it is no wait. What comes after it has to be the start of something new.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from . import step_times
from .mixed_numbers import joined, unmarked


def _any(words: str) -> str:
    return "(?:" + "|".join(words.split()) + ")"


# --- the words of a wait ----------------------------------------------------------------------------------

# Never part of the name of what waits: small words that start something else, heat and what is on it, and work.
_NO_THING = _any(
    "and or then with without on in into onto over under at to from for by as while until till if unless not no never but when whenever after before during "
    "first second third last final next other half halves remaining rest batch batches one two three both some any more less up down off out again every each once twice often always "
    "low lowest medium high heat hot warm boiling simmering gentle hob burners? flames? stove stovetop cooker grill griddle smoker barbecue bbq broiler coals? charcoal embers fire "
    "light gas element ring kettle microwave fryer steamer wok skillet saucepans? pots? pans? oil fat caramel toffee fudge brittle syrup candy sugar jam "
    "between per through within inside outside near beside against above below behind via plus than so that which who where because though also too just only even instead except almost nearly quite very "
    "stir turn toss baste brush flip check rotate swap shake skim spritz mist spray glaze prick poke fold knead punch knock scrape whisk beat mix add pour spoon ladle drizzle "
    "sprinkle scatter top uncover open close remove take watch keep tend feed refill drain change cook fry boil simmer steam poach broil brown sear reduce melt preheat chop slice "
    "dice cut peel grate make prepare roll shape divide is are be have has will should can may you we")
_THING = (rf"(?!{_NO_THING}\b)(?!(?!jelly\b)\w+ly\b)(?!(?!(?:dress|stuff|fill|frost|ic|topp|pudd|dumpl|herr|str|w|k)ings?\b)\w+ing\b)[^\W\d_][\w'’-]*")
_THINGS = rf"(?:\s+{_THING}){{0,6}}?"
_COLD_PLACE = r"\b(?:in|into|to)\s+(?:(?:the|a|your)\s+)?(?:fridge|refrigerator|freezer)\b"
_OVEN_PLACE = (r"\b(?:(?:in|into|to)\s+(?:(?:the|a|an|your)\s+)?(?:(?:pre-?heated|hot|moderate)\s+)*oven\b|"
               r"(?:in|on)\s+the\s+(?:middle|cent(?:re|er)|bottom|top)\s+(?:(?:rack|shelf|part)\s+)?of\s+the\s+oven\b)")
_KINDS = (r"(?:(?:the|a|an|its|their|your)\s+)?(?:(?:wire|cooling|cake|baking|roasting|middle|cent(?:re|er)|lower|upper|top|bottom|cool|dark|dry|warm|clean|airtight|large|small|"
          r"cutting|chopping|carving|serving|loaf|springform|muffin|pie|prepared|greased|lined|buttered|draught-free|draft-free|kitchen)\s*,?\s+)*")
_KEPT = rf"\b(?:in|on|onto|to)\s+{_KINDS}(?:racks?|counter(?:top)?|worktop|bench|board|place|spot|cupboard)\b|\bat\s+(?:cool\s+)?room\s+temp(?:erature)?\b"  # nothing under it is on
_DISH = rf"\b(?:in|into|on|onto|to)\s+{_KINDS}(?:shelf|position|tins?|pans?|dish(?:es)?|trays?|sheets?|mou?lds?|bowls?|container|bag|jars?|plate|platter|marinade)\b"
_LIQUID = (r"\bin\s+(?:(?:plenty\s+of|some|the|a|its|their|bowl\s+of|cold|cool|iced?|tepid|lukewarm|fresh|clean|salted)\s+)*"
           r"(?:water|milk|buttermilk|brine|marinade|tea|juices?)\b")
_SOMEWHERE = rf"(?:{_COLD_PLACE}|{_OVEN_PLACE}|{_KEPT}|{_DISH})"
_COVER = (r"(?:(?:a|an|the|some|its|your)\s+)?(?:(?:clean|damp|dry|alumini?um|tin|kitchen|plastic|cling|tea|dish|baking|parchment|greaseproof|oiled|greased|"
          r"tight-fitting|(?:layer|sheet|piece)\s+of)\s+)*(?:foil|film|clingfilm|wrap|paper|parchment|lid|towel|tea-towel|cloth|plate)\b")
_HOW = r"(?:(?:loosely|tightly|lightly|well|partially|partly)\s+)*"

_REST = r"(?:cool(?:\s+down)?|rest|relax|rise|proof|prove|stand|sit|set|firm(?:\s+up)?|chill|soak|marinate|macerate|mingle|meld|develop|dry|thaw|defrost)\b"
_DONE = r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?)"  # it is done, and then the wait starts
_LEADS = [re.compile(x, re.I) for x in (
    r"(?:now|next|finally|then)\s*,?\s+",
    rf"cover{_THINGS}\s*{_HOW}(?:\s*with\s+{_COVER})?{_DONE}",
    rf"wrap{_THINGS}\s*{_HOW}(?:\s*in\s+{_COVER})?{_DONE}",
    rf"(?:pour|spoon|tip|spread|put|place|pop|return|transfer|move|slide|press)(?:\s+the\s+pan)?{_THINGS}\s+{_SOMEWHERE}{_DONE}",
    rf"(?:remove|take){_THINGS}\s+(?:from|out\s+of|off)\s+the\s+(?:oven|heat|fridge|refrigerator|tin|hob|stove){_DONE}")]
# (how it starts, what kind of wait). "thing": what waits stands behind the verb. "place": only somewhere that is named.
_STARTS = [(re.compile(x, re.I), kind) for x, kind in (
    (r"(?:bake|roast)\b", "oven thing"), (r"(?:chill|refrigerate|freeze)\b", "cold thing"),
    (r"(?:marinate|macerate|soak)\b", "cold thing"), (r"(?:rise|proof|prove)\b", "cold thing"),
    (rf"(?:let|allow)(?P<what>{_THINGS})\s+(?:to\s+)?(?P<verb>{_REST})", "rest"),
    (rf"(?:leave|set\s+aside)(?P<what>{_THINGS})\s+to\s+(?P<verb>{_REST})", "rest"),
    (rf"set(?P<what>{_THINGS})\s+aside\b", "rest"), (r"set\s+aside\b", "rest thing"),
    (r"(?:cool|rest|stand|thaw|defrost)\b", "rest thing"),
    (r"leave\b", "rest thing place"), (r"(?:put|place|pop|return)\b", "rest thing appliance"))]
_COLD_VERB = re.compile(r"(?:chill|rise|proof|prove|soak|marinate|macerate)\b", re.I)
_DOUGH = re.compile(r"\b(?:dough|batter|sponge|starter|levain|poolish|biga)\b", re.I)
_NUMBER_OF_TIME = r"\d+\s*(?:(?:-|–|to|or)\s*\d+\s*)?-?\s*(?:min|hour|hr|h\b)"
_HEAT_AT = re.compile(rf"at\s+(?:(?!{_NUMBER_OF_TIME})(?:\d{{2,3}}\s*(?:°|º|˚|degrees?)\s*(?:fahrenheit|celsius|[fc]\b)?|\d{{2,3}}\s*[fc]\b|\d{{3}}\b|fan\b|gas(?:\s+mark)?\s*\d\b)[\s(),/]*)+", re.I)
_BEFORE = (r"before\s+(?:serving|slicing|carving|cutting|unmou?lding|turning\s+(?:it\s+|them\s+)?out|removing\s+(?:it\s+|them\s+)?from\s+the\s+(?:tin|pan|dish|mou?ld)|"
           r"transferring\s+(?:it\s+|them\s+)?to\s+a\s+(?:wire\s+|cooling\s+)?rack|using|icing|frosting|rolling(?:\s+(?:it\s+)?out)?|baking|roasting|cooking|grilling|frying|shaping|eating)\b(?:\s+(?:it|them)\b)?")
_CHUNKS = [(name, re.compile(x, re.I)) for name, x in (
    ("cold", _COLD_PLACE), ("hot", _OVEN_PLACE), ("kept", _KEPT), ("dish", _DISH), ("liquid", _LIQUID), ("dish", rf"{_HOW}(?:un)?covered(?:\s+{_HOW}(?:with|by|in)\s+{_COVER})?"),
    ("", rf"{_HOW}(?:wrapped|tented)\s+{_HOW}(?:with|in|under)\s+{_COVER}"), ("", rf"(?:with\s+(?:the|a|its)\s+)?lid\s+on\b|under\s+{_COVER}"),
    ("", r"(?:completely|fully|slightly|thoroughly|undisturbed|again|a\s+(?:little|bit))\b"), ("", r"(?:skin|cut|breast|fat|seam)[\s-]side[\s-](?:up|down)\b"),
    ("", rf"to\s+(?:{_REST}|room\s+temperature\b)"), ("", _BEFORE))]
_NIGHT = re.compile(r"(?:(?:for|or|at\s+least|up\s+to|preferably|ideally)\s+)*(?:overnight\b|until\s+(?:the\s+(?:next|following)\s+(?:day|morning)|tomorrow)\b)", re.I)
_LONG = re.compile(r"(?:(?:for|or|about|around|approximately|roughly|another|a\s+further|at\s+least|a\s+minimum\s+of|(?P<most>up\s+to))\s+)*", re.I)
_OR_MORE = re.compile(r"\s+or\s+(?:more|longer|so)\b", re.I)
_UNTIL = re.compile(r"(?:or\s+)?(?:just\s+)?(?:until|till)\b", re.I)
_SIGN = re.compile(rf"\s*(?:(?:the|your){_THINGS}\s+(?:is|are|has|have|feels?|looks?|turns?)\b|" + _any(
    "golden brown browned lightly light deep deeply pale just almost nearly very set firm firmed up doubled double in size bulk volume risen well cooked through done tender soft softened bubbly "
    "bubbling crisp crispy puffed puffy cool cooled cold chilled completely fully slightly warm enough to handle touch the a an it they is are has have been and or frozen solid hard skewer toothpick "
    "tester knife inserted into centre center middle comes out clean top tops edges sides crust cheese filling surface juices run clear springs back needed ready serve use room temperature all over around on")
    + r"\b)", re.I)


@dataclass(frozen=True)
class Wait:
    seconds: int  # 0: only "overnight"
    night: bool
    cold: bool  # nothing hot in it: named, and not guessed from what is missing
    oven: bool
    most: bool  # "up to 2 hours" is no time it takes
    tail: str  # what the sentence says after ", then"


def sentences(text: str) -> list[str]:
    """With every time as a number and a unit."""
    text = joined(unmarked(html.unescape(text or "")).replace("\u00a0", " "))
    for pattern, plain in step_times._IN_WORDS:
        text = pattern.sub(plain, text)
    return [s.strip() for s in step_times._SENTENCE.split(text) if s.strip()]


def times_in(some: list[str]) -> int:
    return sum(len(list(step_times._TIME.finditer(s))) for s in some)


def wait_at(s: str, at: int = 0, leads: int = 2) -> Wait | None:
    """The wait that the sentence is from ``at`` on, or None when one word of it is not understood."""
    for start, kind in _STARTS:
        if not (m := start.match(s, at)):
            continue
        said = m.groupdict()
        ends = [m.end()]
        if "thing" in kind:
            for _ in range(6):
                if not (more := re.compile(rf"\s+{_THING}", re.I).match(s, ends[-1])):
                    break
                ends.append(more.end())
        for end in ends:
            if found := _rest_of(s, end, kind, said.get("verb") or "", (said.get("what") or "") + s[m.end():end]):
                return found
    if leads:
        for lead in _LEADS:
            if (m := lead.match(s, at)) and m.end() > at and (found := wait_at(s, m.end(), leads - 1)):
                return found
    return None


def _rest_of(s: str, i: int, kind: str, verb: str, what: str) -> Wait | None:
    seen: list[str] = []
    seconds, night, most, tail = 0, False, False, ""
    while True:
        i = re.compile(r"[\s,()]*").match(s, i).end()
        if i >= len(s) or re.compile(r"[.!;]*\s*$").match(s, i):
            break
        if m := re.compile(r"(?:and\s+)?then\b[\s,]*", re.I).match(s, i):
            tail = s[m.end():]
            break
        if m := _NIGHT.match(s, i):
            if night:
                return None
            night, i = True, m.end()
            continue
        lead = _LONG.match(s, i)
        if m := step_times._TIME.match(s, lead.end()):
            length = step_times.stated(f"Bake for {m[0]}.")
            if seconds or not length:
                return None
            seconds, most, i = length, bool(lead["most"]), m.end()
            if more := _OR_MORE.match(s, i):
                i = more.end()
            continue
        if "oven" in kind or "hot" in seen:
            if (m := _HEAT_AT.match(s, i)) and "at" not in seen:
                seen.append("at")
                i = m.end()
                continue
        m = _UNTIL.match(s, i)
        if m or "until" in seen:
            end = start = m.end() if m else i
            while sign := _SIGN.match(s, end):
                end = sign.end()
            if end > start:
                seen.append("until")
                i = end
                continue
        name, m = next(((name, m) for name, chunk in _CHUNKS if (m := chunk.match(s, i))), ("", None))
        if not m:
            return None
        seen.append(name)
        i = m.end()
    if not (seconds or night):
        return None
    if "place" in kind and not {"cold", "hot", "kept"} & set(seen) or "appliance" in kind and not {"cold", "hot"} & set(seen):
        return None  # "leave for 20 minutes" may be on the stove
    oven = "oven" in kind or "hot" in seen
    return Wait(seconds, night, not oven and ("cold" in kind or "cold" in seen or bool(_COLD_VERB.match(verb) or _DOUGH.search(what))), oven, most, tail)


# --- what comes after it ----------------------------------------------------------------------------------

_NUM = r"(?:\d+|half|an?|one|two|three|four|five|six|ten|fifteen|twenty|thirty|forty)"
_LENGTH = r"(?:minutes?|mins?|hours?|hrs?)"
# It happens during a wait, whatever else the sentence says.
_DURING = re.compile(
    rf"\b(?:meanwhile|in the meantime|at the same time|simultaneously|during|throughout|(?:half|mid|part)[-\s]?way|(?:this|that|the baking|the cooking|the resting) time|"
    rf"while(?!\s+(?:still|warm|hot)\b)|as\s+(?:it|they|the|this|that|these|those|you)\b|after\s+(?:the first|about|around|another)?\s*{_NUM}\b[^.,;]*{_LENGTH}|"
    rf"{_LENGTH}\s+(?:in\b|into\b|from\b|before\b|left\b|remain\w*|to go\b|later\b|mark\b)|-(?:minute|hour) mark|hourly|"
    rf"(?:last|first|final)\s+(?:{_NUM}\b|(?:\w+\s+){{0,3}}(?:{_LENGTH}|half|third|quarter|stretch|stage|part))|(?:towards?|near|before|until|at)\s+the\s+(?:very\s+)?(?:end\b(?!\s+of)|finish)|at\s+(?:about\s+|the\s+)?{_NUM}[-\s]{_LENGTH}|before\s+(?:it|they)\b|remaining\s+(?:time|{_NUM}\s+{_LENGTH})|"
    r"too\s+(?:quickly|fast|much|soon|dark|brown|dry)|(?:if|when|whenever|where)\b[^.;]*\b(?:brown|burn|dark|dr(?:y|ies)|catch|stick|stuck|low|evaporat|colou?r|bubbl)\w*|"
    r"(?:as|if|when|where)\s+(?:needed|necessary|required)|keep(?:ing)?\s+(?:an\s+eye|\w+ing)|intervals?|continu\w*|need(?:s|ing)?\s+\w+ing|when\s+you)\b", re.I)
# How often: of this wait, unless the sentence is itself about something that cooks.
_OFTEN = re.compile(r"\b(?:every|twice|(?:\w+\s+)?times|often|occasional\w*|frequent\w*|regular\w*|periodic\w*|constant\w*|from time to time|now and (?:then|again)|every so often|once"
                    r"(?=\s*(?:$|[.,;)]|or\b|more\b|an?\b|in\b|during\b|per\b|after\b|half)))", re.I)
# "When half done", "once it starts to colour": not over yet. "Once the dough has risen" is.
_NOT_YET = re.compile(r"\b(?:when|once|as soon as)\b(?:[^,.;]*\b(?:half|nearly|almost|just|start\w*|begin\w*)\b|(?![^,.;]*\b(?:cool(?:ed)?|cold|chilled|rested|risen|done|baked|cooked|roasted|set|ready|"
                      r"doubled|frozen|firm|marinated|soaked|proofed|proved|out|finished|warm)\b))", re.I)
_LEAD_IN = (r"(?:(?:then|next|now|finally|carefully|gently|lightly|afterwards)\s*,?\s+|to\s+(?:serve|finish|assemble)\s*,\s*|for\s+the\s+[^,.:]{1,30}[,:]\s*|(?:in|on|using|with)\s+(?:an?|another|the|your|floured|damp)\s+[^,.]{1,40},\s*|"
            r"(?:once|when|after)\b[^,.]{1,60},\s*)*")
_COOKS = re.compile(rf"^{_LEAD_IN}(?:cook|fry|pan-fry|deep-fry|stir-fry|saut[eé]|sear|brown|grill|broil|boil|bring|simmer|poach|steam|toast|melt|heat|preheat|bake|roast)\b", re.I)
_NEW = re.compile(
    rf"^{_LEAD_IN}(?:" + _any(
        "remove take transfer lift unmou?ld invert serve enjoy slice cut carve divide shape form roll add mix combine whisk beat stir drain strain discard let allow leave cool rest chill "
        "refrigerate freeze store dust sprinkle garnish decorate top spread place put arrange line grease butter peel chop dice mince grate prepare make wash rinse pat season taste blend "
        "puree process mash crush halve trim core pipe dip coat dissolve warm reheat assemble fill layer scoop drop shred tear unwrap portion marinate soak")
    + r"\b|pour\b[^.]*\b(?:in|into|through|onto)\b|(?:turn|tip)\b(?:\s+(?!over\b)[\w'’-]+){0,4}?\s+(?:out|off|onto)\b|fold\s+(?:in|into)\b|set\s+(?:\w+\s+){0,4}aside\b|"
    r"(?:punch|knock)\b[^.]*\b(?:down|back)\b|cover\b[^.]*(?:,|\band)\s*(?:then\s+)?(?:chill|refrigerate|leave|let|allow|rest|set aside|freeze|store)\b)", re.I)
_AT_IT = re.compile(rf"^{_LEAD_IN}(?:baste|rotate|flip|swap|shake|scrape|spritz|mist|spray|skim|brush|prick|check|watch|swirl|toss|give|turn(?!\b[^.]*\b(?:out|off|onto)\b)|fold(?!\s+(?:in|into)\b))\b", re.I)
_WARNS = re.compile(r"\b(?:not|never|\w+n['’]t|sure|certain|(?:take|with) care|look\w*|watch\w*|burn\w*|dry(?:ing)? out|keep\w*)\b", re.I)
_LID = re.compile(r"\b(?:foil|tent|lid)\b", re.I)
_LID_FINE = re.compile(rf"^{_LEAD_IN}(?:remove|take|discard|line|unwrap)\b", re.I)
_SAYS = re.compile(rf"^(?:it|they|this|these|(?:the|your){_THINGS})\s+(?:should|will|is|are)\s+(?:be\s+|have\s+|feel\s+|look\s+)?(?:{_SIGN.pattern})+[\s.!]*$", re.I)
_LEAVE_IT = re.compile(r"^(?:do not|don['’]t)\s+(?:open the (?:oven|door|oven door|lid)|lift the lid|disturb (?:it|them)|touch (?:it|them)|peek)[^,;]*$", re.I)
# A step further on that goes back into it: "while the cake bakes", "with 10 minutes to go"
_DOING = r"(?:bak|roast|cook|chill|cool|ris|proof|prov|rest|marinat|soak|stand|sit|freez)\w*"
_FAR = re.compile(rf"\bwhile\b[^.;]*\b{_DOING}|\b{_LENGTH}\s+(?:before\s+(?:the\s+end|it|they)|left|remain\w*|to go)\b|(?:half|mid|part)[-\s]?way\s+(?:through|into)\s+(?:the\s+)?{_DOING}|"
                  rf"\b(?:last|first|final)\b[^.;]{{0,25}}\bof\s+(?:the\s+)?{_DOING}|\bduring\s+(?:the\s+)?{_DOING}", re.I)
_MEANWHILE = re.compile(r"\b(?:meanwhile|in the meantime|at the same time|while\s+(?:the|it|they|this|that|those|these|your?))\b", re.I)


def _goes_back(s: str) -> bool:
    return bool(_DURING.search(s) or not _COOKS.match(s) and _OFTEN.search(s) or _LID.search(s) and not _LID_FINE.match(s))


def _new(s: str) -> bool:
    return bool(_COOKS.match(s) or _NEW.match(s))


def free(after: list[str], later: list[list[str]], *, known: bool = True) -> bool:
    """Nothing that comes after a wait goes back into it. ``after``: the sentences behind it in its own step, ``later``: those of each later step.
    Up to the first that clearly starts something new every sentence has to be understood (``known``), and the next step is looked at as a whole."""
    new = cooks = False
    for n, step in enumerate([after, *later]):
        if n > 1 and new:
            if any(_FAR.search(s) for s in step):
                return False
            continue
        for s in step:
            cooks = cooks or bool(_COOKS.match(s))
            if _LEAVE_IT.match(s):
                continue
            if _goes_back(s) or not cooks and (_AT_IT.match(s) or _NOT_YET.search(s) or _WARNS.search(s)) or known and not new and not (_new(s) or _SAYS.match(s)):
                return False
            new = new or _new(s)
    return True


def busy(before: list[list[str]]) -> bool:
    """Something of the steps before (the nearest one last) goes on during this one."""
    return any(_MEANWHILE.search(s) for step in before[-2:] for s in step) or any(
        re.search(rf"\bevery\b[^.,;]*{_LENGTH}", s, re.I) and not _COOKS.match(s) for step in before[-1:] for s in step)


def wait_in(own: list[str], fits) -> tuple[Wait, list[str]] | None:
    """The first wait in a step of the recipe for which ``fits`` holds, and the sentences after it. What stands before it in its sentence is done by then."""
    for n, s in enumerate(own):
        for word in re.finditer(r"\b[^\W\d_]", s):
            found = wait_at(s, word.start())
            if found and fits(found):
                lead = re.split(r"\bthen\b", s[:word.start()], flags=re.I)[-1]
                work = re.search(r"\b(?:bast|turn|stirr|rotat|flipp|watch|check|swirl|toss|shak|brush|spoon|whisk)ing\b", lead, re.I)
                if work or _DURING.search(lead) or _OFTEN.search(lead) or busy([own[:n]]):
                    return None
                return found, ([found.tail] if found.tail else []) + own[n + 1:]
    return None


# --- made ahead -------------------------------------------------------------------------------------------

_HEAT = re.compile(r"°|\b(?:bak|roast|cook|fry|fri(?!dge)|saut|sear|brown|grill|broil|barbecu|bbq|smok|simmer|boil|poach|steam|brais|stew|toast|melt|heat|hot|warm|oven|hob|stove|burner|flame|fire|coal|"
                   r"skillet|wok|saucepan|reduc|carameli|blanch|char|scald|microwav|cooker|kettle|pressure|griddle|degrees)\w*|\b(?:pans?|pots?|low|medium|high)\b", re.I)
_KEEP = (rf"(?:cover(?:ed)?\s*(?:and|,)?\s*)?(?:keep|kept|stored?|refrigerated?|chill(?:ed)?|freeze|frozen)(?:\s+(?:it|them))?(?:\s*(?:chilled|covered|{_COLD_PLACE}|in\s+an\s+airtight\s+container|"
         r"until\s+(?:needed|required|ready\s+to\s+(?:use|serve))))*")
_AHEAD = re.compile(rf"^(?:(?:the|this|these|your)\s+)?(?:{_THING}\s+){{0,5}}?(?:(?:can|may)\s+(?:also\s+)?be\s+)(?:made|prepared|assembled|mixed|shaped|refrigerated|chilled|frozen)\s+"
                    r"(?:(?:up\s+to|about|at\s+least)\s+)?(?:(?:\d+|an?|one|two|three|several|a\s+few|a\s+couple\s+of)(?:\s*(?:-|–|to|or)\s*(?:\d+|two|three))?\s+(?:hours?|days?|weeks?|months?)\s+)?"
                    rf"(?:ahead(?:\s+of\s+time)?|in\s+advance|before|beforehand|the\s+(?:day|night|evening)\s+before)(?:\s*(?:,|and)\s*(?:then\s+)?{_KEEP})?[\s.!;]*$", re.I)
_CAN_AHEAD = re.compile(r"^(?:Can|May)\b")  # "Can be made 2 days ahead."
_MAKE_AHEAD = re.compile(r"^make[-\s]ahead(?:\s+(?:tip|note))?\s*[:–—-]\s*", re.I)
_KEEP_IT = re.compile(rf"^{_KEEP}[\s.!;]*$", re.I)


def ahead(text: str) -> bool:
    """The step says that it can be made ahead, and nothing in it is cooked or hot."""
    if _HEAT.search(text or ""):
        return False
    some = sentences(text)
    if some and (m := _MAKE_AHEAD.match(some[0])):
        found = wait_at(some[0], m.end())
        return bool(found and found.cold and not found.tail and (found.night or found.seconds >= 4 * 3600) and all(_KEEP_IT.match(s) for s in some[1:]))
    return any(_AHEAD.match(_CAN_AHEAD.sub("It can", s)) for s in some) and all(
        _AHEAD.match(_CAN_AHEAD.sub("It can", s)) or _KEEP_IT.match(s) or _NEW.match(s) and not _goes_back(s) for s in some)


def hot(text: str) -> bool:
    return bool(_HEAT.search(text))
