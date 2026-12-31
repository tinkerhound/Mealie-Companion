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

# A food that the AI put in, and what in the recipe means that it was there, also under another name. The word itself always counts. Left out: words that
# are often only a name for what is there (meat, fish, dough, sauce, herbs, spices, berries, chocolate chips for "chips").
_NUTS = r"nut|almond|pecan|hazelnut|cashew|pistachio|macadamia|praline|marzipan|frangipane|granola|trail\s+mix"
_SPIRITS = r"alcohol|liqu|spirit|booze|brandy|cognac|rum\b|whisk(?:e)?y|bourbon|vodka|gin\b|tequila|sherry|port\b|marsala|vermouth|kirsch|amaretto|kahl|cointreau|grand\s+marnier|limoncello|baileys"
_CHILI = r"chil[il]|jalape|serrano|habanero|cayenne|sriracha|pepper|hot\s+sauce|spic"
_FOODS = tuple((word, f"{word}|{more}" if more else word) for word, more in (
    ("water", r"boil|simmer|rins|wash|drain|soak|steam|poach|blanch|pasta|noodle|liquid|ice|broth|stock|wet|damp"), ("salt", r"season"),
    ("oil", r"greas|fry|fried|spray|butter|fat\b|saut|vinaigrette|dressing"), ("sugar", r"sweet|syrup|frosting|icing"), ("garlic", r"clove"), ("onions?", r"shallot|scallion|leek"),
    (r"lemon(?:\s+juice)?", r"citrus|lime"), (r"limes?(?:\s+juice)?\b", r"citrus|lemon"), (r"oranges?(?:\s+(?:juice|zest))?\b", r"citrus|clementine|mandarin|tangerine|satsuma"),
    ("parsley", r"herb"), (r"(?:cilantro|coriander)\b", r"cilantro|coriander|herb"), (r"mint\b", r"herb"), ("basil", r"herb|pesto"), ("thyme", r"herb"), ("rosemary", r"herb"), ("oregano", r"herb|italian"),
    (r"dill\b", r"herb"), ("chives?", r"herb|scallion|spring\s+onion|green\s+onion"), (r"sage\b", r"herb"), (r"bay\s+lea(?:f|ves)", r"bay|herb|bouquet"),
    ("vanilla", r"extract|custard"), ("cinnamon", r"spice"), ("nutmeg", r"spice"), ("ginger", r"spice"), (r"cumin\b", r"spice|curry"), ("paprika", r"spice"), (r"turmeric", r"spice|curry"),
    (r"(?:black\s+|white\s+|ground\s+)*pepper\b", r"season|spice|peppercorn"), (r"(?:chil(?:i|li|ie|lie)(?:e?s)?|jalape[nñ]os?|cayenne|hot\s+sauce|sriracha)\b", _CHILI),
    ("vinegar", r"dressing|vinaigrette|pickl"), ("honey", r"sweeten"), ("mustard", r"dressing|vinaigrette"), (r"soy\s+sauce", r"soy|tamari|shoyu|marinade"), ("mayo(?:nnaise)?", r"mayo|aioli"),
    ("cheese|parmesan|cheddar|mozzarella|feta", r"chees|parmesan|cheddar|mozzarella|feta|ricotta|gruy|pecorino|brie|gouda|mascarpone|halloumi|paneer|manchego"),
    (r"milk\b", r"buttermilk|cream|dairy|latte"), (r"(?:whipped\s+|heavy\s+|sour\s+|double\s+|ice\s+)?cream\b(?!\s+(?:the|together|until|butter))", r"cream|custard|cr[eè]me|dairy|half[\s-]and"), (r"yogh?urt", r"yogh?urt|skyr|raita"),
    (r"(?:melted\s+)?butter\b(?!\s+(?:the|a|an|your|each)\b)", r"butter|ghee|margarine|greas|roux"), (r"eggs?\b|egg\s*wash", r"egg|yolk|mayo|omelet|meringue"), (r"corn\s?starch|corn\s?flour", r"starch|corn\s?flour|slurry"),
    (r"(?:(?:toasted|chopped)\s+)*(?:nuts|walnuts?|almonds?|pecans?|hazelnuts?|cashews?|pistachios?|peanuts?|pine\s+nuts?)\b", _NUTS), (r"sesame(?:\s+seeds?)?", r"tahini|everything\s+bagel"),
    (r"(?:(?:red|white|dry|dry\s+white|dry\s+red)\s+)?wine\b(?!\s+vinegar)", r"wine|champagne|prosecco|chardonnay|pinot|merlot|cabernet|sauvignon|chianti|burgundy|sherry|marsala|vermouth|mulled"),
    (r"(?:brandy|cognac|rum|whisk(?:e)?y|bourbon|vodka|gin|tequila|sherry|marsala|vermouth|kirsch|amaretto|liqueur)\b", _SPIRITS), (r"beer\b", r"ale\b|lager|stout|guinness"),
    (r"(?:ice\s+cubes?|handful\s+of\s+ice|crushed\s+ice|ice)\b(?!\s+(?:cream|bath|water|the))", r"iced?\b|frozen|freez|cold|chill"), ("tomato(?:es)?(?:\s+paste)?", r"tomat|passata|marinara|ketchup|salsa"), ("carrots?", r"vegetable|mirepoix"),
    ("celery", r"vegetable|mirepoix"), ("mushrooms?", r"mushroom|porcini|shiitake|cremini|portobello"), ("spinach", r"greens"), ("avocados?", r"avocado|guacamole"), (r"olives?\b(?!\s+oil)", r"olive|tapenade"), (r"bacon|pancetta|ham\b", r"bacon|pancetta|ham\b|lardon|prosciutto|pork|gammon"),
    (r"(?:shrimps?|prawns?)\b", r"shrimp|prawn|seafood|shellfish"), (r"anchov(?:y|ies)", r"anchov"), (r"bread\s?crumbs|panko", r"crumb|panko|bread"), (r"(?:chicken\s+|beef\s+|vegetable\s+)?(?:stock|broth)\b", r"stock|broth|bouillon|liquid|consomm|cooking\s+water|juices"),
    ("raisins?|sultanas?", r"raisin|sultana|currant|dried\s+fruit"), (r"coconut(?:\s+milk)?", ""), (r"cocoa(?:\s+powder)?", r"choco|cacao"), (r"chocolate", r"cocoa|cacao|choco|brownie|ganache|nutella"),
    (r"(?:powdered|icing|confectioners'?)\s+sugar", r"powdered|icing|confection|sugar"), (r"(?:maple\s+)?syrup", r"syrup|sugar|honey|glaze"), (r"baking\s+(?:powder|soda)|yeast", r"baking\s+(?:powder|soda)|bicarb|yeast|sourdough|self[\s-]?rais|leaven|starter"),
))

# (as new steps say it, what in the recipe means that it was there)
_KINDS = tuple((re.compile(rf"\b(?:{new})\b"), re.compile(rf"\b(?:{there})")) for new, there in (
    # what is done
    (r"(?:discard|throw\s+(?:away|out)|toss\s+out|dispose\s+of)(?:ing|ed)?", r"discard|throw|toss\s+(?:out|away)|dispos|get\s+rid|remov|pour\s+(?:off|out|away)|tip\s+(?:off|out|away)|take\s+(?:out|off)|leave\s+behind"),
    (r"reserv(?:e|ing)|save\s+(?:the|some|a)", r"reserv|sav(?:e|ing)|set\s+(?:[a-z]+\s+){0,4}aside|keep|remaining|the\s+rest|left"),
    (rf"cover(?:ing)?(?!\s+(?:[a-z]+\s+){{0,4}}(?:with|by)\s+(?!{_LID}))|with\s+(?:a|the|its)\s+lid|put\s+(?:on\s+)?the\s+lid(?:\s+on)?", r"cover|lid\b|lids\b|wrap|foil|seal|tent|airtight|plastic|cling|film|towel|closed"),
    (rf"greas(?:e|ing)|greased\s+{_PAN}|(?:spray|oil|butter)\s+(?=(?:the|a|an|your|each)\s){_PAN}|cooking\s+spray|non-?stick\s+spray", rf"greas|spray|prepar(?:e|ed)\s+{_PAN}|oil(?:ed)?\s+{_PAN}|butter(?:ed)?\s+{_PAN}|(?:brush|coat|rub)\w*\s+{_PAN}"),
    (r"flour\s+(?:the|a|your)\s+(?:[a-z]+\s+)?(?:surface|counter|board|pan|tin)|(?:lightly\s+)?floured\s+(?:[a-z]+\s+)?(?:surface|counter|board|pan|tin)", r"flour(?:ed)?\s+(?:the\s+|a\s+|your\s+|[a-z]+\s+){0,2}(?:surface|counter|board|pan|tin|hands|bench)|floured|dust"),
    (r"let(?:\s+[a-z]+){1,4}\s+(?:rest|stand|sit)|(?:rest|stand)\s+for", r"rest(?:s|ed|ing)?\b|stand|sit|set\s+(?:[a-z]+\s+){0,4}aside|cool|wait|relax|leave|ris(?:e|ing)|proof"),
    (r"let(?:\s+[a-z]+){1,4}\s+cool|cool(?:\s+[a-z]+){0,3}\s+(?:completely|slightly|on\s+a)", r"cool|cold|chill|rest(?:s|ed|ing)?\b|stand|sit\b|room[\s-]+temp|lukewarm|fridge|refrigerat|warm"),
    (r"chill(?:ing)?|refrigerat(?:e|ing)|(?:in|into|to)\s+the\s+(?:fridge|refrigerator|freezer)|freez(?:e|ing)", r"chill|refrigerat|fridge|freez|frozen|cold|cool|ice\b|overnight|set\b"),
    (r"rins(?:e|ing)|wash(?:ing)?", r"rins|wash|clean|scrub|soak|under\s+(?:cold|running)"),
    (r"pat(?:ting)?(?:\s+[a-z]+){0,4}\s+dry|(?:paper|kitchen)\s+towels?|kitchen\s+(?:paper|roll)", r"kitchen\s+(?:paper|roll)|dry\b|dried\s+(?:off|with)|towel|pat(?:s|ted|ting)?\b|blot|drain"),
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
    (r"deglaz(?:e|ing)", r"deglaz|scrap|bits"), (r"(?:de-?bon(?:e|ing)|remove\s+(?:the\s+|any\s+)?(?:pin\s+)?bones)", r"de-?bon|bone"), (r"(?:push|press|rub|pass|put)(?:\s+[a-z]+){0,3}\s+through\s+a|ricer|potato\s+masher", r"through|ricer|mash|siev|strain|press|pur[eé]e"),
    (r"skim(?:ming)?", r"skim|foam|scum|fat\b"), (r"scrap(?:e|ing)\s+(?:down|up|the\s+(?:sides?|bottom|bowl))", r"scrap|deglaz|bits|the\s+sides"),
    (r"slic(?:e|ing)|cut(?:ting)?\s+(?:the|it|them|into)|chop(?:ping)?|dic(?:e|ing)|carv(?:e|ing)",
     r"slic|cut|chop|dic(?:e|ed|ing)|minc|carv|hal(?:f|ve)|shred|grat(?:e|ed|ing)|piece|wedge|square|strip|quarter|trim|julienn|cub(?:e|ed|es)|tear|torn|divid|bars?\b|chunk"),
    (r"tap(?:ping)?\s+(?:the\s+)?(?:pan|tin|tray|bowl)", r"tap\b|tapping|bang|bubbles"), (r"bast(?:e|ing)", r"bast(?:e|ing)|brush|spoon"),
    # what is used
    (r"(?:line(?:d)?\s+(?:[a-z-]+\s+){0,5}with\s+)?(?:paper\s+|cupcake\s+|muffin\s+)?liners?|(?:paper|cupcake|muffin)\s+cases?", r"liner|lined|(?:paper|cupcake|muffin)\s+(?:cases?|cups?)"),
    (r"(?:line(?:d)?\s+(?:[a-z-]+\s+){0,5}with\s+)?(?:parchment(?:\s+paper)?|(?:baking|wax|waxed|greaseproof)\s+paper|(?:a\s+)?silicone\s+(?:baking\s+)?mat)", r"parchment|paper\b|silicone|baking\s+mat|liner"),
    (r"(?:alumini?um\s+|tin\s+)?foil", r"foil|tent"), (r"plastic\s+wrap|cling\s+(?:film|wrap)", r"plastic|cling|wrap|film"),
    (r"(?:wear(?:ing)?\s+)?(?:[a-z]+\s+)?gloves|oven\s+mitts?|pot\s*holders?", r"glove|mitt|pot\s*holder|bare\s+hands"),
    (r"(?:(?:a|the)\s+)?(?:wire|cooling)\s+rack", r"rack|wire"), (r"microwave(?:[\s-]?(?:safe|proof))?", r"microwav"), (r"(?:oven|heat)[\s-]?(?:safe|proof)", r"(?:oven|heat)[\s-]?(?:safe|proof)|dish|bowl|pan\b|pot\b|casserole|jug"),
    (r"(?:electric\s+|hand\s+|stand\s+)?mixer|(?:immersion\s+)?blender|food\s+processor", r"mixer|beaters?\b|electric|blend|process|puls(?:e|ing)|pur[eé]e|machine|whizz|blitz"),
    (r"toothpick|skewers?|(?:meat\s+|instant-read\s+)?thermometer|cake\s+tester", r"toothpick|skewer|thermometer|tester|internal|clean\b|knife"),
    (r"double\s+boiler|water\s+bath|ice\s+bath|ice\s+water", r"double\s+boiler|bain|bath|iced?\b|over\s+(?:a\s+pot\s+of\s+)?simmering"),
    (r"(?:damp|clean|kitchen|tea)\s+(?:kitchen\s+|tea\s+)?(?:towel|cloth)", r"towel|cloth|cover|damp"), (r"(?:zip(?:per)?[\s-]?(?:top|lock)?|plastic|freezer|piping)\s+bag", r"bag|pip(?:e|ing)|zip"),
    # foods
    *((rf"(?<!-){word}", there) for word, there in _FOODS)))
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
