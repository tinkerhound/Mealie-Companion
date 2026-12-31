"""What the AI put in clearer steps without saying so: "discard the solids", "with paper liners", "wearing gloves".

The AI is asked to list what it added, and sometimes leaves something out. Each kind of action or thing that matters is in the list below, with the
words that mean it was in the recipe already: "remove the bay leaf" may become "discard the bay leaf". It counts as added only when none of those is
anywhere in the recipe: its steps, ingredients, notes, description or name. Other new words are not noticed, and general ones (pan, bowl, stir, heat,
place, serve) are left out on purpose. English only.

Nothing is refused for it: the page says it, and with CLEANUP_AUTO the suggestion waits for an OK (``cleanup_feature.nothing_to_check``).
"""

from __future__ import annotations

import re

_PAN = r"(?:(?:the|a|an|your|each)\s+)?(?:[a-z-]+\s+){0,2}?(?:pan|tin|dish|sheet|tray|skillet|mold|mould|cups|ramekins?)"
_LID = r"a\s+lid|the\s+lid|its\s+lid|lid|foil|alumini?um|plastic|cling|film|parchment|a\s+(?:clean\s+|damp\s+|kitchen\s+|tea\s+)*(?:towel|cloth)|a\s+plate|wrap"

# (as new steps say it, what in the recipe means that it was there)
_KINDS = tuple((re.compile(rf"\b(?:{new})\b"), re.compile(rf"\b(?:{there})")) for new, there in (
    # what is done
    (r"(?:discard|throw\s+(?:away|out)|toss\s+out|dispose\s+of)(?:ing|ed)?", r"discard|throw|toss\s+(?:out|away)|dispos|get\s+rid|remov|pour\s+(?:off|out|away)|tip\s+(?:off|out|away)|take\s+(?:out|off)|leave\s+behind"),
    (r"reserv(?:e|ing)|save\s+(?:the|some|a)", r"reserv|sav(?:e|ing)|set\s+(?:[a-z]+\s+){0,4}aside|keep|remaining|the\s+rest|left"),
    (rf"cover(?:ing)?(?!\s+(?:[a-z]+\s+){{0,4}}(?:with|by)\s+(?!{_LID}))|with\s+(?:a|the|its)\s+lid|put\s+(?:on\s+)?the\s+lid(?:\s+on)?", r"cover|lid\b|lids\b|wrap|foil|seal|tent|airtight|plastic|cling|film|towel|closed"),
    (rf"greas(?:e|ing)|(?:spray|oil|butter)\s+(?=(?:the|a|an|your|each)\s){_PAN}|cooking\s+spray|non-?stick\s+spray", rf"greas|spray|prepar(?:e|ed)\s+{_PAN}|oil(?:ed)?\s+{_PAN}|butter(?:ed)?\s+{_PAN}|(?:brush|coat|rub)\w*\s+{_PAN}"),
    (r"flour\s+(?:the|a|your)\s+(?:[a-z]+\s+)?(?:surface|counter|board|pan|tin)|(?:lightly\s+)?floured\s+(?:[a-z]+\s+)?(?:surface|counter|board|pan|tin)", r"flour(?:ed)?\s+(?:the\s+|a\s+|your\s+|[a-z]+\s+){0,2}(?:surface|counter|board|pan|tin|hands|bench)|floured|dust"),
    (r"let(?:\s+[a-z]+){1,4}\s+(?:rest|stand|sit)|(?:rest|stand)\s+for", r"rest(?:s|ed|ing)?\b|stand|sit|set\s+(?:[a-z]+\s+){0,4}aside|cool|wait|relax|leave|ris(?:e|ing)|proof"),
    (r"let(?:\s+[a-z]+){1,4}\s+cool|cool(?:\s+[a-z]+){0,3}\s+(?:completely|slightly|on\s+a)", r"cool|cold|chill|rest(?:s|ed|ing)?\b|stand|sit\b|room[\s-]+temp|lukewarm|fridge|refrigerat|warm"),
    (r"chill(?:ing)?|refrigerat(?:e|ing)|(?:in|into|to)\s+the\s+(?:fridge|refrigerator|freezer)|freez(?:e|ing)", r"chill|refrigerat|fridge|freez|frozen|cold|cool|ice\b|overnight|set\b"),
    (r"rins(?:e|ing)|wash(?:ing)?", r"rins|wash|clean|scrub|soak|under\s+(?:cold|running)"),
    (r"pat(?:ting)?(?:\s+[a-z]+){0,4}\s+dry|paper\s+towels?", r"dry\b|dried\s+(?:off|with)|towel|pat(?:s|ted|ting)?\b|blot|drain"),
    (r"(?:peel|trim)(?:ing)?", r"peel|trim|skin|shell|par(?:e|ed|ing)\b"),
    (r"(?:remove|take\s+out|scoop\s+out)\s+(?:the\s+)?(?:seeds?|pits?|cores?|stems?|stones?)|de-?seed|devein", r"seed|pit(?:s|ted)?\b|core|stem|stone|devein|hull"),
    (r"flip(?:ping)?|turn(?:ing)?(?:\s+[a-z]+){1,4}\s+over|turn(?:ing)?\s+(?:once|halfway|occasionally)|rotat(?:e|ing)", r"flip|turn|rotat|fold|(?:each|both|other|per|a|second)\s+sides?"),
    (r"stir(?:ring)?\s+(?:occasionally|often|frequently|constantly|regularly|continuously|now\s+and\s+then|from\s+time\s+to\s+time|once\s+or\s+twice)",
     r"occasional|often|frequent|constant|continu|regular|now\s+and\s+then|now\s+and\s+again|time\s+to\s+time|once\s+or\s+twice|sometimes|every|stirring|whisking|keep\s+(?:stir|whisk|mix)|(?:while|whilst)\s+(?:you\s+)?(?:stir|whisk|mix)"),
    (r"season(?:ing)?(?:\s+(?:with|to|the))|taste\s+(?:and|it|the|for)|adjust\s+the\s+seasoning", r"season|taste|salt|pepper|spic"),
    (r"garnish(?:ing)?", r"garnish|top|sprinkl|scatter|decorat|serve\s+with"),
    (r"stor(?:e|ing)|airtight|leftovers", r"stor(?:e|ed|ing|age)\b|airtight|leftover|keeps?\b|container|jar\b|jars\b|fridge|refrigerat|freez"),
    (r"sift(?:ing)?", r"sift|siev|strainer"), (r"strain(?:ing)?", r"strain|siev|drain|colander|filter|cheesecloth"),
    (r"drain(?:ing)?", r"drain|strain|colander|siev|get\s+rid|(?:pour|tip)\s+(?:off|out|away)|slotted"),
    (r"knead(?:ing)?", r"knead|work\s+the\s+dough"), (r"marinat(?:e|ing)", r"marina|overnight|brin(?:e|ing)|rub"), (r"toast(?:ing)?", r"toast|roast|brown"), (r"soak(?:ing)?(?!\s+(?:in|up)\b)", r"soak|steep|overnight|water"),
    (r"prick(?:ing)?|pierc(?:e|ing)|pok(?:e|ing)|score", r"prick|pierc|pok(?:e|ing)|scor(?:e|ed|ing)|holes?\b|slits?\b|slash|fork|vent|skewer|toothpick"),
    (r"skim(?:ming)?", r"skim|foam|scum|fat\b"), (r"scrap(?:e|ing)\s+(?:down|up|the\s+(?:sides?|bottom|bowl))", r"scrap|deglaz|bits|the\s+sides"),
    (r"slic(?:e|ing)|cut(?:ting)?\s+(?:the|it|them|into)|chop(?:ping)?|dic(?:e|ing)|carv(?:e|ing)",
     r"slic|cut|chop|dic(?:e|ed|ing)|minc|carv|hal(?:f|ve)|shred|grat(?:e|ed|ing)|piece|wedge|square|strip|quarter|trim|julienn|cub(?:e|ed|es)|tear|torn|divid|bars?\b|chunk"),
    (r"tap(?:ping)?\s+(?:the\s+)?(?:pan|tin|tray|bowl)", r"tap\b|tapping|bang|bubbles"), (r"bast(?:e|ing)", r"bast(?:e|ing)|brush|spoon"),
    # what is used
    (r"(?:line(?:d)?\s+(?:[a-z-]+\s+){0,5}with\s+)?(?:paper\s+|cupcake\s+|muffin\s+)?liners?", r"liner|lined|(?:paper|cupcake|muffin)\s+(?:cases?|cups?)"),
    (r"(?:line(?:d)?\s+(?:[a-z-]+\s+){0,5}with\s+)?(?:parchment(?:\s+paper)?|(?:baking|wax|waxed|greaseproof)\s+paper|(?:a\s+)?silicone\s+(?:baking\s+)?mat)", r"parchment|paper\b|silicone|baking\s+mat|liner"),
    (r"(?:alumini?um\s+|tin\s+)?foil", r"foil|tent"), (r"plastic\s+wrap|cling\s+(?:film|wrap)", r"plastic|cling|wrap|film"),
    (r"(?:wear(?:ing)?\s+)?(?:[a-z]+\s+)?gloves|oven\s+mitts?|pot\s*holders?", r"glove|mitt|pot\s*holder|bare\s+hands"),
    (r"(?:(?:a|the)\s+)?(?:wire|cooling)\s+rack", r"rack|wire"), (r"(?:microwave|oven|heat)[\s-]?(?:safe|proof)", r"(?:microwave|oven|heat)[\s-]?(?:safe|proof)|microwav"),
    (r"(?:electric\s+|hand\s+|stand\s+)?mixer|(?:immersion\s+)?blender|food\s+processor", r"mixer|beaters?\b|electric|blend|process|puls(?:e|ing)|pur[eé]e|machine|whizz|blitz"),
    (r"toothpick|skewers?|(?:meat\s+|instant-read\s+)?thermometer|cake\s+tester", r"toothpick|skewer|thermometer|tester|internal|clean\b|knife"),
    (r"double\s+boiler|water\s+bath|ice\s+bath|ice\s+water", r"double\s+boiler|bain|bath|iced?\b|over\s+(?:a\s+pot\s+of\s+)?simmering"),
    (r"(?:damp|clean|kitchen|tea)\s+(?:kitchen\s+|tea\s+)?(?:towel|cloth)", r"towel|cloth|cover|damp"), (r"(?:zip(?:per)?[\s-]?(?:top|lock)?|plastic|freezer|piping)\s+bag", r"bag|pip(?:e|ing)|zip"),
    # foods
    *((rf"(?<!-){word}", there) for word, there in (
        ("water", r"water|boil|simmer|rins|wash|drain|soak|steam|poach|blanch|pasta|noodle|liquid|ice|broth|stock|wet|damp"), ("salt", r"salt|season"), ("oil", r"oil|greas|fry|fried|spray|butter|fat\b|saut"),
        ("sugar", r"sugar|sweet|syrup|frosting|icing"), ("garlic", r"garlic"), ("onions?", r"onion|shallot|scallion|leek"), ("lemon(?:\\s+juice)?", r"lemon|citrus|lime"), ("parsley", r"parsley|herb"),
        ("vanilla", r"vanilla"), ("cinnamon", r"cinnamon|spice"), ("vinegar", r"vinegar"), ("honey", r"honey"), ("cheese", r"chees|parmesan|cheddar|mozzarella|feta|ricotta|gruy|pecorino|brie|gouda|mascarpone")))))
_REST = re.compile(r"(?:\s+(?!(?:and|or|then|until|before|after|while|so|if|when|because|for|to|at|in|on|from)\b)[a-z'-]+){0,4}")


def _plain(text: str) -> str:
    return " ".join((text or "").replace("’", "'").lower().split())


def added(recipe: dict, new_texts: list[str], said: list[str]) -> list[str]:
    """What the new steps say that is not in the recipe, in their own words. ``said``: what the AI listed itself."""
    source = [recipe.get("name"), recipe.get("description"), *said]
    source += [s.get(key) for s in recipe.get("recipeInstructions") or [] for key in ("text", "title", "summary")]
    source += [n.get(key) for n in recipe.get("notes") or [] for key in ("text", "title")]
    from .cleanup_checks import ingredient_text
    was, out = _plain("\n".join([*filter(None, source), ingredient_text(recipe.get("recipeIngredient") or [])])), []
    spans: list[tuple[int, int, int]] = []
    texts = list(map(_plain, new_texts))
    for new, there in _KINDS:
        if there.search(was):
            continue
        for k, text in enumerate(texts):
            if m := new.search(text):
                end = _REST.match(text, m.end()).end()
                if not any(k == at and m.start() < b and a < end for at, a, b in spans):  # "line the tin with foil" once
                    spans.append((k, m.start(), end))
                break
    for k, start, end in sorted(spans):
        out.append(texts[k][start:end])
    return list(dict.fromkeys(out))
