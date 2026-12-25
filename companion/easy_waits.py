"""Is a step of a recipe nothing but a wait, and is the cook free the whole time? For the breaks in an easy copy (``easy_notes.py``).

A wrong "you can sit down" ruins food or leaves something hot alone, a missing one costs nothing. So there is no list of what must not be
in a step, which would never end. It is the other way round: every word of the sentence has to be understood, as what waits, where, how
long, until when or under what cover. One word left over, and it is no wait. The same for what comes after it: until a sentence says that the
wait is over (out of the oven, cooled, served, shaped), each one has to be understood as work on something else. And nothing that an earlier
step put on the heat may still be there.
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
    rf"(?:add|submerge){_THINGS}(?:\s+in\s+the\s+(?:brine|water|marinade))?{_DONE}",
    rf"wrap{_THINGS}\s*{_HOW}(?:\s*in\s+{_COVER})?{_DONE}",
    rf"(?:pour|spoon|tip|spread|put|place|pop|return|transfer|move|slide|press)(?:\s+the\s+pan)?{_THINGS}\s+{_SOMEWHERE}{_DONE}",
    rf"(?:remove|take){_THINGS}\s+(?:from|out\s+of|off)\s+the\s+(?:oven|heat|fridge|refrigerator|tin|hob|stove){_DONE}")]
# (how it starts, what kind of wait). "thing": what waits stands behind the verb. "place": only somewhere that is named.
_STARTS = [(re.compile(x, re.I), kind) for x, kind in (
    (r"(?:bake|roast)\b", "oven thing"), (r"(?:bake|roast)\s+the\s+sheet\s+pan\b", "oven"), (r"(?:chill|refrigerate|freeze)\b", "cold thing fridge"),
    (r"slow[-\s]roast\b", "oven thing"), (r"braise\b", "oven thing appliance"), (r"(?:marinate|macerate|soak|brine|press\s+the\s+tofu)\b", "cold thing"), (r"cure\b", "cold thing appliance"),
    (rf"salt{_THINGS}\s+and\s+(?:leave|let\s+(?:stand|sit|rest))\b", "rest"), (r"(?:rise|proof|prove)\b", "cold thing"),
    (rf"(?:let|allow)(?P<what>{_THINGS})\s+(?:to\s+)?(?P<verb>{_REST})", "rest"),
    (rf"(?:leave|set\s+aside)(?P<what>{_THINGS})\s+to\s+(?P<verb>{_REST})", "rest"),
    (rf"set(?P<what>{_THINGS})\s+aside\b", "rest"), (r"set\s+aside\b", "rest thing"),
    (r"(?:cool|rest|stand|thaw|defrost)\b", "rest thing"),
    (r"leave\b", "rest thing place"), (r"(?:put|place|pop|return)\b", "rest thing appliance"))]
_COLD_VERB = re.compile(r"(?:chill|rise|proof|prove|soak|marinate|macerate)\b", re.I)
_DOUGH = re.compile(r"\b(?:dough|batter|sponge|starter|levain|poolish|biga)\b", re.I)
_DRY = re.compile(r"\b(?:\w*beans|chickpeas|lentils|(?:split\s+)?peas|pulses|rice|\w*nuts|almonds|cashews|barley|wheat|bulgur|grains?|seeds|raisins|dried\s+\w+)\b", re.I)  # what may soak on the counter
# What must not stay warm for hours: a line would look like a yes to that.
RAW = re.compile(r"\b(?:meat|beef|pork|lamb|veal|mutton|venison|chicken|turkey|duck|poultry|bacon|ham|sausages?|mince|brisket|steaks?|ribs?|roast|fish|salmon|tuna|cod|trout|haddock|prawns?|shrimps?|crab|scallops?|squid|mussels|"
                 r"clams|oysters|seafood|eggs?|yolks?|milk|buttermilk|cream|yogh?urt|cheese|ricotta|mascarpone|mozzarella|custard|patty|patties|burgers?|meatballs?|tofu|stock|broth|marinades?|marinate[ds]?|ceviche)\b", re.I)
_PLACES = frozenset("oven fridge refrigerator freezer tin pan dish tray sheet bowl counter foil lid cover the and for to of in".split())
_NUMBER_OF_TIME = r"\d+\s*(?:(?:-|–|to|or)\s*\d+\s*)?-?\s*(?:min|hour|hr|h\b)"
_HEAT_AT = re.compile(rf"at\s+(?:(?!{_NUMBER_OF_TIME})(?:\d{{2,3}}\s*(?:°|º|˚|degrees?)\s*(?:fahrenheit|celsius|[fc]\b)?|\d{{2,3}}\s*[fc]\b|\d{{3}}\b|fan\b|gas(?:\s+mark)?\s*\d\b)[\s(),/]*)+", re.I)
_BEFORE = (r"before\s+(?:serving|slicing|carving|cutting|unmou?lding|turning\s+(?:it\s+|them\s+)?out|removing\s+(?:it\s+|them\s+)?from\s+the\s+(?:tin|pan|dish|mou?ld)|"
           r"transferring\s+(?:it\s+|them\s+)?to\s+a\s+(?:wire\s+|cooling\s+)?rack|using|icing|frosting|rolling(?:\s+(?:it\s+)?out)?|baking|roasting|cooking|grilling|frying|shaping|eating)\b(?:\s+(?:it|them)\b)?")
_CHUNKS = [(name, re.compile(x, re.I)) for name, x in (
    ("cold", _COLD_PLACE), ("hot", _OVEN_PLACE), ("kept", _KEPT), ("dish", _DISH), ("liquid", _LIQUID), ("dish", rf"{_HOW}(?:un)?covered(?:\s+{_HOW}(?:with|by|in)\s+{_COVER})?"),
    ("", rf"{_HOW}(?:wrapped|tented)\s+{_HOW}(?:with|in|under)\s+{_COVER}"), ("", rf"(?:with\s+(?:the|a|its)\s+)?lid\s+on\b|under\s+{_COVER}"),
    ("", r"(?:completely|fully|slightly|thoroughly|undisturbed|again|a\s+(?:little|bit))\b"), ("", r"(?:skin|cut|breast|fat|seam)[\s-]side[\s-](?:up|down)\b"),
    ("", r"in\s+(?:the|its)\s+(?:foil|parcels?)\b"), ("", rf"to\s+(?:{_REST}|room\s+temperature\b)"), ("", _BEFORE))]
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
    fridge: bool  # the recipe says so in words: the fridge, the freezer, chill
    keeps: bool  # or it needs none: dough, or beans that soak, and not on the counter
    tail: str  # what the sentence says after ", then"
    names: frozenset[str]  # the words of its sentence: what waits is one of them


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
            if found := _rest_of(s, at, end, kind, said.get("verb") or "", (said.get("what") or "") + s[m.end():end]):
                return found
    if leads:
        for lead in _LEADS:
            if (m := lead.match(s, at)) and m.end() > at and (found := wait_at(s, m.end(), leads - 1)):
                return found
    return None


def _rest_of(s: str, at: int, i: int, kind: str, verb: str, what: str) -> Wait | None:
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
    names = frozenset(map(_one, re.findall(r"[^\W\d_][\w'’-]*", s[:len(s) - len(tail)]))) - _PLACES
    fridge = not oven and ("fridge" in kind or "cold" in seen)
    keeps = not oven and "kept" not in seen and bool(re.search(r"\b(?:dough|starter|levain|poolish|biga)\b", what, re.I) or not what.strip() and re.match(r"(?:rise|proof|prove)\b", verb or s[at:], re.I) or s[at:at + 4].lower() == "soak" and _DRY.search(what))
    return Wait(seconds, night, not oven and ("cold" in kind or "cold" in seen or bool(_COLD_VERB.match(verb) or _DOUGH.search(what))), oven, most, fridge, keeps, tail, names)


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
# A point in the time of the wait, or something that goes back in: "at 45", "minute 20", "10 minutes early", "put it back"
_POINT = re.compile(rf"\bat\s+(?:(?:about|around|roughly|the)\s+)*(?:\d{{1,2}}\b(?!\s*(?:°|º|˚|degrees?))|hour\b|{_NUM}[-\s]*{_LENGTH})|\bminute\s+\d|\bafter\s+(?:the\s+)?(?:\d+|hour)\b|\bfrom\s+then\b|\bearl(?:y|ier)\b|\bcarry(?:ing)?\s+on\b|"
                    rf"\bback\s+(?:in|into|to|on|under|inside)\b|\b(?:put|slide|pop|place)\b[^.;]*\bback\b|\breturn\b|\beach\s+(?:\w+\s+)?{_LENGTH}|\b(?:the|this|that)\s+(?:period|point|mark)\b|\bto\s+go\b|"
                    r"\b(?:see|check|test|if|whether|centre|center|middle|now|halfway|alongside|beside)\b", re.I)
# How often: of this wait, unless the sentence is itself about something that cooks.
_OFTEN = re.compile(r"\b(?:every|twice|(?:\w+\s+)?times|often|occasional\w*|frequent\w*|regular\w*|periodic\w*|constant\w*|from time to time|now and (?:then|again)|every so often|once"
                    r"(?=\s*(?:$|[.,;)]|or\b|more\b|an?\b|in\b|during\b|per\b|after\b|half)))", re.I)
_COOKS = re.compile(r"^(?:then\s+)?(?:cook|fry|pan-fry|deep-fry|stir-fry|saut[eé]|sear|brown|grill|broil|boil|bring|simmer|poach|steam|toast|melt|heat|preheat|bake|roast)\b", re.I)
_WARNS = re.compile(r"\b(?:not|never|\w+n['’]t|sure|certain|(?:take|with) care|look\w*|watch\w*|burn\w*|dry(?:ing)? out|keep\w*)\b", re.I)
_LID = re.compile(r"\b(?:foil|tent|lid)\b", re.I)
_SAYS = re.compile(rf"^(?:it|they|this|these|(?:the|your){_THINGS})\s+(?:should|will|is|are)\s+(?:be\s+|have\s+|feel\s+|look\s+)?(?:{_SIGN.pattern})+[\s.!]*$", re.I)
_LEAVE_IT = re.compile(r"^(?:do not|don['’]t)\s+(?:open the (?:oven|door|oven door|lid)|lift the lid|disturb (?:it|them)|touch (?:it|them)|peek)[^,;]*$", re.I)
# A step further on that goes back into it, although the wait was over before: "while the cake bakes", "Tip: turn it halfway"
_DOING = r"(?:bak|roast|cook|chill|cool|ris|proof|prov|rest|marinat|soak|stand|sit|freez)\w*"
_FAR = re.compile(rf"\bwhile\b[^.;]*\b{_DOING}|\b{_LENGTH}\s+(?:before\s+(?:the\s+end|it|they)|left|remain\w*|to go)\b|(?:half|mid|part)[-\s]?way\s+(?:through|into)\s+(?:the\s+)?{_DOING}|"
                  rf"\b(?:last|first|final)\b[^.;]{{0,25}}\bof\s+(?:the\s+)?{_DOING}|\bduring\s+(?:the\s+)?{_DOING}", re.I)
_TIP = re.compile(r"^(?:tips?|notes?|cook['’]s (?:tip|note)|hint)\b\s*[:.–—-]*\s*", re.I)
_AT_IT = re.compile(r"^(?:then\s+)?(?:baste|rotate|flip|swap|shake|scrape|spritz|mist|spray|skim|brush|prick|check|watch|swirl|toss|give|stir(?!-)|turn|fold|spoon)\b", re.I)
_MEANWHILE = re.compile(r"\b(?:meanwhile|in the meantime|at the same time|while\s+(?:the|it|they|this|that|those|these|your?))\b", re.I)
_REST_WORD = rf"(?:{_REST}|soften\b)"
# The sentences of a recipe are read clause by clause: what is done, with what, and the rest.
_COOKING = "bake roast grill broil barbecue fry pan-fry deep-fry stir-fry saute sauté sear brown cook boil simmer poach steam toast reheat"
_PREPARING = ("make prepare mix combine whisk beat whip cream sift peel chop slice dice mince grate zest trim halve quarter core crush mash measure weigh wash rinse clean tear shred cube cut juice crumble deseed pit shell "
              "blend puree toast fry saute sauté boil cook melt warm heat steam simmer grease butter line set pick")
_MOVING = "pour tip transfer spoon ladle scrape spread press pot pile divide put place remove lift take turn move slide pop get pull scoop strain drain arrange layer set empty"
_ALL_VERBS = set((_COOKING + " " + _PREPARING + " " + _MOVING + " add stir season fold roll shape form knead stretch punch knock serve enjoy eat carve unmould unmold invert portion split unwrap cool rest stand let leave allow chill refrigerate "
                  "freeze store thaw churn process garnish decorate dust ice frost top sprinkle scatter drizzle brush glaze finish squeeze dip dredge coat thread pat bring keep start switch reduce lower raise cover uncover wrap fill stuff "
                  "drop return give toss baste swirl shake flip rotate swap score prick skim continue carry marinate soak rub tie melt preheat light have work use dissolve assemble whizz pulse plate begin discard slash "
                  "soften wilt crisp thicken colour color").split())
_COOKING, _PREPARING, _MOVING = map(frozenset, (_COOKING.split(), _PREPARING.split(), _MOVING.split()))
_ENDS_WHAT = set("in into onto on out off from to with for until till over under through by at between among across before after so while as aside down up back again completely well together of without uncovered covered and".split()) | {"&"}
_SMALL = set("the a an your its their this that these those some any each all both remaining chilled cooled rested risen marinated soaked baked cooked roasted warm cold hot whole still cooked".split())
_PRONOUNS = {"it", "them", "everything", "each", "one"}


@dataclass(frozen=True)
class _Clause:
    text: str
    verb: str
    what: tuple[str, ...]  # without "the": () says nothing, so it is about what is in hand
    rest: str

    def about(self, names: frozenset[str]) -> bool:
        """It is done with what is in hand, or with one of ``names``."""
        return not self.what or self.what[-1] in _PRONOUNS or "&" not in self.rest.split(" ")[:1] and _one(self.what[-1]) in names


def _one(word: str) -> str:
    return re.sub(r"(?<=\w\w)(?:es|s)$", "", word.lower())


def _clauses(s: str) -> list[_Clause]:
    """"Peel and slice the apples, then mix with sugar": what does not start with a verb belongs to the clause before it."""
    parts: list[str] = []
    for part in re.split(r"\s*(?:[,;:]\s*(?:and\s+)?(?:then\s+)?|\band\s+(?:then\s+)?|\bthen\s+)", s.strip().rstrip(".!; ")):
        part = re.sub(r"^(?:carefully|gently|lightly|finely|thinly|roughly|coarsely|finally|next|then|immediately)\s+", "", part.strip(), flags=re.I)
        if not part:
            continue
        if parts and part.split()[0].lower() not in _ALL_VERBS:
            parts[-1] += " & " + part
        else:
            parts.append(part)
    out = []
    for part in parts:
        verb, *words = part.split()
        if words[1:] and words[0].lower() in ("out", "up", "off", "back", "down") and words[1].lower() not in _ENDS_WHAT and not re.search(r"\b(?:heat|hob|stove|burner|flame)$", part, re.I):  # "lift out the ham"
            words = [*words[1:], words[0]]
        k = next((i for i, w in enumerate(words) if w.lower() in _ENDS_WHAT and not (w == "well" and words[i - 1:i] in (["a"], ["the"])) or verb.lower() in ("let", "leave", "allow") and re.match(_REST_WORD, w, re.I) or re.search(r"\d", w) or w.lower().endswith("ly")), len(words))
        out.append(_Clause(part, verb.lower(), tuple(w.lower().strip("()") for w in words[:k] if w.lower() not in _SMALL or w.lower() == "each"), " ".join(words[k:]).lower()))
    for k in range(len(out) - 2, -1, -1):  # "peel and slice the apples"
        if not out[k].what and not out[k].rest and out[k].verb in _PREPARING and out[k + 1].verb in _PREPARING:
            out[k] = _Clause(out[k].text, out[k].verb, out[k + 1].what, out[k + 1].rest)
    return out


_OUT_OF = re.compile(r"^(?:out\s+)?(?:from|out of|off)\s+(?:(?:the|its|their)\s+)?(?:(?:cake|loaf|baking|roasting)\s+)?(?:oven|fridge|refrigerator|freezer|marinade|brine|water|liquid|tins?|pans?|mou?lds?|dish|bowl|tray)\b|^out\b(?!\s+(?:the|a|any|some)\b)", re.I)
_ONTO = re.compile(r"^(?:to|on|onto|into)\s+(?:(?:a|an|the|your)\s+)?(?:(?:clean|lightly|floured|wire|cooling|cutting|chopping|carving|serving|warm|warmed|large|airtight|storage)\s+)*(?:racks?|board|surface|plates?|platter|work\s*surface|worktop|counter|bag|container)\b", re.I)
_INTO_TIN = re.compile(r"^(?:in|into|to|onto|on)\s+(?:(?:the|a|an|your|prepared|greased|lined|buttered|oiled|loaf|cake|baking|pizza)\s+)*(?:tins?|pans?|trays?|sheets?|oven)\b", re.I)
_PIECES = re.compile(r"^(?:(?:in|into)\s+(?!the\b)|with\b|on\b|crosswise|lengthways|$)", re.I)
_SETS = frozenset(map(_one, "mousse jelly jello granita sorbet parfait semifreddo pudding panna cotta ganache custard gelato dough batter marinade mixture mix".split()))  # what is chilled, frozen or rises: rarely something else
_BACK_IN = re.compile(r"\b(?:again|away|re-?freeze|re-?chill)\b", re.I)
_HANDLING = frozenset("baste rotate flip swap shake scrape stir turn fold beat whisk slash score prick return toss swirl".split())
_FINISHING = re.compile(r"\b(?:parsley|coriander|cilantro|chives|basil|mint|dill|herbs|(?:icing|powdered|confectioners['’]?)\s+sugar|cocoa|(?:rasp|straw|blue|black)?berries|fruit|(?:whipped\s+)?cream|custard|sprinkles)$", re.I)
_DOUGHS = frozenset(map(_one, "dough pastry mixture mix loaf base circle rectangle".split()))
_OVER_ONCE = re.compile(r"^(?:once|when|after)\s+(?:(?P<what>it|they|(?:the|your)\s+[\w'’ -]+?)\s+)?(?:(?:has|have|is|are|it['’]s)\s+)?(?:been\s+)?(?:completely\s+|fully\s+|well\s+)?(?P<done>[a-z]+)(?:\s+(?:in\s+size|through|completely|enough\s+to\s+handle))?,", re.I)
_DONE_OVEN = set("cool cooled cold baked cooked done cooling baking".split())
_DONE_COLD = _DONE_OVEN | set("chilled rested risen doubled set firm frozen marinated soaked proofed proved thawed ready chilling resting rising marinating soaking proofing freezing".split())


def _over(c: _Clause, wait: Wait) -> bool:
    """This clause can only be done when the wait is over: out of the oven or the fridge, cooled, served, shaped, or what waited is used."""
    verb, rest, own = c.verb, c.rest, c.about(wait.names)
    if verb == "make" and c.what[-1:] == ("gravy",):
        return bool(re.search(r"\b(?:juices|drippings)\b", rest))
    if verb == "pat" and c.what == ("dry",):
        return not wait.oven
    if verb == "scoop" and c.what == ("flesh",):
        return True
    if not own:
        return not wait.oven and verb in ("roll", "shape", "form", "divide") and _one(c.what[-1]) in _DOUGHS and not re.search(r"\b(?:over|around|about)\b", rest)
    if verb in ("serve", "enjoy", "eat", "plate"):
        return True
    if verb in ("remove", "take", "lift", "get", "pull", "turn", "tip", "transfer", "move", "slide", "put", "place", "pop", "arrange"):
        return bool(_ONTO.match(rest) or verb not in ("put", "place", "pop", "slide", "move", "arrange") and _OUT_OF.match(rest) or not wait.oven and verb not in ("remove", "take", "get", "pull") and _INTO_TIN.match(rest))
    if verb in ("carve", "unmould", "unmold", "invert", "portion", "cool", "rest", "stand", "store", "refrigerate", "chill", "freeze", "garnish", "decorate", "ice", "frost", "split"):
        return True
    if verb in ("slice", "cut", "shred", "divide", "halve", "scoop"):
        return bool(_PIECES.match(rest) or rest.startswith("between"))
    if verb in ("let", "leave", "allow"):
        return bool(re.search(rf"\b{_REST_WORD}", c.text, re.I))
    if verb in ("top", "sprinkle", "scatter", "drizzle", "finish", "dust"):
        return bool(_FINISHING.search(rest))
    if verb in ("blend", "puree", "process"):
        return not rest or rest.startswith("until")
    if verb == "season":
        return rest == "to taste"
    if verb in ("bake", "roast", "grill", "broil"):
        return not wait.oven or bool(re.match(r"^(?:at\s+[\d°ºFC/() ]+\s*)?(?:for|until)\b", rest))
    if wait.oven:
        return False
    if verb == "churn":
        return "machine" in rest or "maker" in rest
    if verb in ("drain", "rinse", "pat"):
        return not re.search(r"\b(?:fresh|off|away)\b", rest)
    if verb == "stretch":
        return rest.startswith("into")
    if verb == "roll":
        return not re.search(r"\b(?:over|around|about)\b", rest)
    return verb in ("shape", "form", "dip", "dredge", "thread", "unwrap", "peel") or verb in _COOKING


_NOT_ASIDE = _any("it them they its or without on onto over under at to from by as while till if unless not no never but when whenever after before during first second third last final next other half remaining rest "
                  "more less up down off out again every each once twice often always oven grill door foil tent lid temperature heat rack shelf shelves tray trays side sides top skin edge edges rim crust slits? cross hole holes vent "
                  "slash score juices? marinade brine liquid ice crystals now so that which who where because though also too instead back through around both")
_ASIDE_THING = rf"(?!{_NOT_ASIDE}\b)(?!(?:in|into|with|for|until|of|and)\b)[^\W\d_][\w'’-]*"
_ASIDE_THINGS = rf"{_ASIDE_THING}(?:\s+{_ASIDE_THING}){{0,5}}"
_ASIDE = re.compile(rf"^(?:{_ASIDE_THING}\s+)?(?:\d[\w./]*\s+)?{_ASIDE_THINGS}(?:\s+(?:&|with|of|for\s+the)\s+{_ASIDE_THINGS})*(?:\s+(?:in|into)\s+(?:(?:the|a|an|another|your)\s+)?(?:(?:small|large|medium|clean|dry|separate|serving|bite-sized?|thin|thick|small)\s+)*"
                    r"(?:bowl|jug|blender|processor|mortar|jar|saucepan|pan|pot|skillet|wok|chunks|pieces|cubes|slices|strips|batons|rounds|wedges|rings|matchsticks|dice))?"
                    rf"(?:\s+until(?:\s+(?!at\b)[^\W\d_]+){{1,4}})?(?:\s+for\s+(?:about\s+)?\d+(?:\s*(?:-|–|to)\s*\d+)?\s+{_LENGTH})?$", re.I)
_WARM_UP = re.compile(r"^(?:pre-?)?(?:heat|light)\s+(?:the|your|an?)\s+(?:\w+\s+)?(?:oven|grill|barbecue|bbq|griddle|coals|pan|skillet|wok)(?:\s+to\s+[\d°ºFC/() -]+)?$", re.I)


def _aside(c: _Clause, wait: Wait, seen: bool) -> bool:
    """It is about something else, and every word of it is understood. ``seen``: the sentence named another thing before, which "it" is then."""
    if not wait.oven and _WARM_UP.match(c.text) or re.match(r"^(?:boil the kettle|set the table)$", c.text, re.I):
        return True
    if c.verb == "serve":  # the starter, or a dish that is not named in the wait: what comes after that still has to be understood
        return True
    if c.verb not in _PREPARING or c.verb == "cut" and not re.search(r"\b(?:in|into)\b", c.rest) or not wait.oven and c.what and _one(c.what[-1]) in _SETS:
        return False
    if seen and c.what and c.what[-1] in ("it", "them") and not c.rest:
        return True
    return bool(c.what) and not c.about(wait.names) and bool(_ASIDE.match(c.text.split(None, 1)[1] if " " in c.text else ("the " + " ".join(c.what))))


def _goes_back(s: str, wait: Wait | None = None, often: bool = True) -> bool:
    return bool(_DURING.search(s) or _POINT.search(s) or often and not _COOKS.match(s) and _OFTEN.search(s) or _LID.search(s) and not (wait and wait.cold))


def _read(s: str, wait: Wait) -> str:
    """"over": the wait ended before this. "aside": it does not touch what waits. "": it may."""
    if _LEAVE_IT.match(s) or _SAYS.match(s):
        return "aside"
    some = _clauses(s)
    if some and some[0].verb in ("let", "leave", "allow", "rest", "stand", "cool"):
        s = re.sub(r"\bbefore\s+(?:serving|slicing|carving|cutting|scooping)\b", "", s, flags=re.I)  # "Let stand 10 minutes before slicing."
    # "Brush with egg and bake until golden": that is after the dough has risen
    baked = {n for n, c in enumerate(some) for x in some[n + 1:] if not wait.oven and x.verb == "bake" and not x.what and c.verb in ("brush", "glaze", "score", "slash", "sprinkle", "scatter", "top", "dust")}
    another = wait.oven and some and some[0].verb in ("chill", "refrigerate", "freeze", "cool", "let") and _over(some[0], wait)  # "Chill for 30 minutes, stirring often." is not in the oven
    if _goes_back(s, wait, not another) or 0 not in baked and _AT_IT.match(s) and not re.match(r"^(?:then\s+)?turn\b[^.]*\b(?:out|onto)\b", s, re.I):
        return ""
    if m := _OVER_ONCE.match(s):
        what = (m["what"] or "").split()
        return "over" if m["done"].lower() in (_DONE_OVEN if wait.oven else _DONE_COLD) and (len(what) < 2 or _one(what[-1]) in wait.names) else ""
    if _WARNS.search(s):
        return ""
    if re.match(r"^to serve\b", s, re.I):
        return "over"
    seen, knocked = False, not wait.oven and some and some[0].verb in ("punch", "knock")
    for n, c in enumerate(some):
        if _over(c, wait):  # unless it goes back in: "Take it out, stir it and freeze it again."
            return "" if _BACK_IN.search(s) and not knocked or any(x.verb in _HANDLING and not re.match(r"^\w+\s+(?:\w+\s+){0,3}?(?:out|onto|into)\b", x.text) for x in some[n + 1:]) else "over"
        if n in baked or c.verb in ("punch", "knock") and not wait.oven and re.match(r"^(?:it |the dough )?(?:down|back)\b", c.text.split(None, 1)[-1], re.I) and some[n + 1:]:
            continue
        if c.verb in ("scatter", "drizzle", "sprinkle", "top", "squeeze", "season", "dust") and any(x.verb == "serve" for x in some[n + 1:]):
            continue
        if not _aside(c, wait, seen):
            return ""
        seen = True
    return "aside" if seen else ""


def free(after: list[str], later: list[list[str]], wait: Wait) -> bool:
    """Nothing that comes after a wait goes back into it. ``after``: the sentences behind it in its own step, ``later``: those of each later step.
    It is not over because something else begins: until a sentence says that it is, each one has to be understood as not touching it."""
    over = False
    for s in [*after, *(s for step in later for s in step)]:
        if tip := _TIP.match(s):
            s = s[tip.end():]
            if _goes_back(s) or _AT_IT.match(s):
                return False
        if over:
            if _FAR.search(s) or _AT_IT.match(s) and _DURING.search(s):
                return False
        elif not (read := _read(s, wait)):
            return False
        else:
            over = read == "over"
    return True


# --- what goes on from before -----------------------------------------------------------------------------

# Work that needs no heat. Any other verb ("soften", "crisp", "temper") may stand for something on the stove, so a step from before has to be understood too.
_COLD_WORK = _PREPARING - set("toast fry saute sauté boil cook melt warm heat steam simmer set".split()) | set(
    "add stir season fold roll shape form knead stretch punch knock carve unmould unmold invert portion split unwrap cool rest stand chill refrigerate freeze store thaw churn process garnish decorate dust ice frost top sprinkle "
    "scatter drizzle brush glaze squeeze dip dredge coat thread pat cover uncover wrap fill stuff toss rub tie marinate macerate soak brine cure salt drain strain discard assemble dissolve whizz blitz pulse plate serve bake roast "
    "preheat submerge crack separate score prick slash hull stone gather flatten pound reserve trim massage crimp dot spread press pour tip scrape spoon ladle divide arrange layer scoop transfer remove take lift empty turn "
    "butter grease line check taste enjoy sieve dilute rehydrate proof prove rise halve smooth level tap toss moisten cream pack use".split())
# Where something is put when that is all that is said: "put the flour in a bowl"
_COLD_SPOT = re.compile(rf"\baside\b|\b{_REST_WORD}|\b(?:in|into|on|onto|to|over|between)\b.*\b(?:bowls?|fridge|refrigerator|freezer|tins?|dish(?:es)?|trays?|sheets?|racks?|board|plates?|jars?|jug|oven|paper|towels?|mixer|processor|blender|"
                        r"surface|worktop|counter|bag|container|sieve|colander|glasses|cases|crust|shell|skewers|platter|marinade|brine|moulds?|molds?|ramekins)\b", re.I)
_BY_HAND = re.compile(r"^(?:in|into|using|with|on)\s+(?:an?|the|your|another)\s+(?:[\w-]+\s+){0,3}(?:bowl|jug|mixer|processor|blender|jar|surface|board|whisk|spoon|fork|spatula|hands|mortar|dish|tray|tin|container|bag)$", re.I)


def _cold(c: _Clause) -> bool:
    if c.verb in ("stir", "whisk") and re.search(r"\b(?:constant\w*|continu\w*|thick\w*|coats|minutes?|hours?)\b", c.rest):
        return False
    if _BY_HAND.match(c.text) or re.match(r"^(?:pre-?)?heat\b[^,;]*\boven\b|^boil the kettle$|^set the table$|.*\bmicrowave\b", c.text, re.I):
        return True
    return c.verb in _COLD_WORK or c.verb in "put set place pop leave let allow get drop slide pile move keep hold bring lower stick".split() and bool(_COLD_SPOT.search(c.text.split(None, 1)[-1])) and not (c.verb == "bring" and "room" not in c.rest)


# Something is on the stove, under the grill or in hot oil. An oven that is on by itself is not in it.
_ON = re.compile(r"\b(?:simmer|boil|reduc|fry|saut|sear|brown|poach|steam|brais|stew|carameli[sz]|sweat|blanch|scald|melt|toast|heat|warm|cook|grill|broil|char|barbecu|bbq|griddl|smok|bubbl|blip|tick|murmur|infus|render|deglaz|flamb)"
                 r"(?:e|es|s|ing|ling|er|ers)?\b|\b(?:frying|sautéing|stove(?:top)?|hob|burners?|flames?|gas|(?:back|front|electric|small|large|low)\s+ring|wok|skillet|saucepans?|pots?|pans?|fryer|pressure|instant\s+pot|coals?|charcoal|fire|embers|range|"
                 r"hot\s+(?:oil|fat|butter)|on\s+(?:a\s+)?(?:very\s+)?(?:low|medium|high|gentle)|(?:to|down)\s+(?:very\s+)?low)\b|\b(?:put|set|get|have|start|keep|leave)\b[^.]*\b(?:on|going)$|\bon\s+to\s+(?:cook|boil|simmer|poach)\b", re.I)
_NOT_ON = re.compile(r"\breduce\s+(?:(?:the\s+)?(?:oven|heat|temperature)\s+)?to\s+\d{3}\s*(?:°|º|˚|degrees?|f\b|c\b)|\b(?:pre-?)?heat(?:ing)?\s+(?:up\s+)?(?:(?:the|your|an)\s+)?oven\b|\bboil(?:ing)?\s+the\s+kettle\b|\bbrown\s+(?:sugar|rice|bread|butter)\b|\bcooking\s+(?:oil|spray|apples?|chocolate)\b|\bon\s+toast\b|"
                     r"\b(?:the|a|with|of)\s+(?:\w+\s+)?(?:stew|toast)\b|\bgrill\s+pan\s+lid\b|\b(?:barbecue|bbq|hot|pan)\s+(?:sauce|juices|drippings)\b|\bwarm\s+(?:water|milk|place|spot)\b|"
                     r"\b(?:cake|loaf|baking|roasting|muffin|springform|bundt|tart|pie|sheet|square|round|prepared|greased|lined|buttered|oiled)\s+(?:sheet\s+)?pans?\b|"
                     r"\b(?:pour|spread|press|scrape|spoon|divide|pat|turn)\b[^,;]*\b(?:in|into|over|onto|between)\s+(?:(?:the|a|your)\s+)?pans?\b|^[^,;]*\bmicrowave\b.*", re.I)
_VESSELS = frozenset(map(_one, "heat mixture pan pot saucepan skillet casserole dish sauce wok".split()))
_KEEPS_ON = set("add stir whisk season return cover uncover turn lower raise bring reduce mix".split())
_COOLS = re.compile(r"\b(?:cool|aside)\b", re.I)


def _still_on(some: list[str], own: str) -> bool:
    """Something that was put on heat, and that no sentence takes off it clearly. ``own``: the sentence of the wait, which may be what it is taken off for."""
    on: list[tuple[frozenset[str], bool]] = []  # its names (none when it is more than one thing), and whether it is only for a while: "until it is thick"
    near = stays = False  # what is in hand is the last of them
    lead = _clauses(own)[:-1]  # "Pour into the tin and bake for 40 minutes."
    for clauses in [*map(_clauses, some), lead]:
        for c in clauses:
            hit = next((k for k in range(len(on) - 1, -1, -1) if c.what and _one(c.what[-1]) in on[k][0]), None)
            if hit is None and near and on and c.about(_VESSELS):
                hit = len(on) - 1
            if hit is None and len(on) == 1 and re.match(r"\w+\s+the\s+hot\b", c.text, re.I):  # "Pour the hot brine over the cucumbers"
                hit = 0
            off = re.search(r"\b(?:off|from)\s+(?:the\s+)?(?:heat|hob|stove|burner|flame|grill|broiler|barbecue|wok|pan)\b", c.text, re.I) or re.search(r"\b(?:turn|switch)\b.*\boff\b", c.text, re.I)
            hot = bool(_ON.search(_NOT_ON.sub(" ", c.text)) or not off and not _cold(c) or c.verb in ("keep", "hold") and re.search(r"\b(?:hot|warm|at)\b", c.text, re.I))
            hot = hot and not (c.verb in _MOVING and re.search(r"\b(?:in|into|to)\s+(?:the|a|your)\s+(?:hot\s+|preheated\s+)?oven\b", c.rest)) and not re.match(r"\w+\s+the\s+hot\s+\w+\s+(?:over|into)\b", c.text, re.I)
            if hit is not None and (off or not hot and (c.verb in ("drain", "strain", "serve") or _COOLS.search(c.text) or c.verb in _MOVING and re.search(r"\b(?:in|into|onto|on|to|over|between|out)\b", c.rest))):
                on.pop(hit)
                near = False
            elif hot and not off:
                if not (near and hit is not None or near and c.verb == "add"):
                    on.append((frozenset() if "&" in c.text or len(c.what) > 3 else frozenset(map(_one, c.what[-1:])) - _VESSELS, False))
                stays = stays and near or c.verb in ("keep", "leave", "let", "put", "set", "start", "get", "have")
                on[-1] = (on[-1][0], not stays and bool(re.search(r"\buntil\b", c.text, re.I)))
                near = True
            else:
                near = near and (c.verb == "add" or not c.what or hit is not None)
                if near and on and c.verb in _KEEPS_ON:  # "Melt the butter. Whisk in the flour."
                    on[-1] = (on[-1][0], not stays)
    # "Heat until it is thick. Chill for 2 hours." What is in hand can't be on the stove then.
    if on and near and (c := (_clauses(own) or [None])[-1]) and not c.what and (on[-1][1] or not stays and re.search(r"\bcool\b", c.text, re.I)):
        on.pop()
    return bool(on)


def busy(before: list[list[str]], own: str = "") -> bool:
    """Something of the steps before (the nearest one last) goes on during this one."""
    return any(_MEANWHILE.search(s) for step in before[-2:] for s in step) or any(
        re.search(rf"\bevery\b[^.,;]*{_LENGTH}", s, re.I) and not _COOKS.match(s) for step in before[-1:] for s in step) or _still_on([s for step in before for s in step], own)


def wait_in(own: list[str], fits, before: list[list[str]]) -> tuple[Wait, list[str]] | None:
    """The first wait in a step of the recipe for which ``fits`` holds, and the sentences after it. ``before``: the steps before this one."""
    for n, s in enumerate(own):
        for word in re.finditer(r"\b[^\W\d_]", s):
            found = wait_at(s, word.start())
            if found and fits(found):
                lead = re.split(r"\bthen\b", s[:word.start()], flags=re.I)[-1]
                work = re.search(r"\b(?:bast|turn|stirr|rotat|flipp|watch|check|swirl|toss|shak|brush|spoon|whisk)ing\b", lead, re.I)
                if work or _DURING.search(lead) or _OFTEN.search(lead) or busy([*before[:-1], [*(before[-1] if before else ()), *own[:n], s[:word.start()]]], s[word.start():]):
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
        _AHEAD.match(_CAN_AHEAD.sub("It can", s)) or _KEEP_IT.match(s) or not _goes_back(s) and [c for c in _clauses(s)[:1] if c.verb in _ALL_VERBS] for s in some)


def says_fridge(text: str) -> bool:
    return bool(re.search(r"\b(?:chill|refrigerat|freez|frozen|fridge)", text, re.I))


def may_stay_out(text: str) -> bool:
    """What a step says can be made ahead is not only for the fridge: a dough, a topping, or "it", when no meat, eggs or milk are in the recipe so far."""
    return bool(re.search(r"\b(?:dough|pastry|topping|crumble|streusel|crust|base|biscuits?|spice\s+\w+|breadcrumbs|it|this|these|they)\b|^(?:can|may)\b", text, re.I))


def hot(text: str) -> bool:
    return bool(_HEAT.search(text))
