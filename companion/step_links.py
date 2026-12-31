"""Which ingredients a step uses: Mealie shows linked ingredients under the step, and they scale with the servings.

The AI proposes (``uses`` in its answer), plain code decides. A step that shows a wrong ingredient is worse than one that
shows none. So the words are read the other way round: a link is only made when every word around the name is one that is
known to be harmless, and one unknown word, number or amount is enough for no link. Nothing is said about it. In short:

- the AI and the words agree: the new step names the ingredient, and so does the original step it comes from
  ("the mixture" names nothing);
- the name can only mean that one line: with two lines of butter there is no link, and "peanut butter" is not butter.
  "The noodles" are the egg noodles when no other line has that word anywhere, or a food of that kind (``_ALONE``);
- the whole amount goes in: "add the sugar" or "add 1 cup sugar" when that is the line's amount, not "enough of the sugar".
  "Add the sugar and half the butter" is all of the sugar; "half the butter and sugar" is not;
- nothing in the step can be about a part of it: "save a handful for the top";
- no other step names it, except to do something with it afterwards ("remove the chicken"): Mealie would show the full
  amount under one of two steps that each use some;
- no step uses something that can be this line and is not named in a way we know. "Top with more", "the remaining ingredients" and
  "garnish with the herbs" can be anything, and so can a word that is in no line. "Add the noodles" can only be the lines with
  that word in them (or a food of that kind, ``_KINDS``: "the cheese" can be the cheddar, and also a line with a name on no
  list here), so the other lines go on. The last word of a line's name alone is a second use of it ("serve with extra sauce"),
  unless that is only done to what is in already ("simmer the sauce", ``_IN_PLACE``);
- "the dry ingredients" (or the wet ones) is a second look at what an earlier step put together by name ("whisk the flour, salt and
  baking powder"), if nothing was done with that yet, every line of flour is in it, and every other line that can be dry is
  named somewhere (``_Groups``). If not, it can be every line that can be dry: those get no link, sugar, salt, nuts and foods
  we do not know too, but butter, eggs and milk go on. "The dry ingredients (flour, sugar and salt)" names them, "(flour through
  salt)" does not. In a recipe with such words, "dust with cocoa powder" gets no link: the list can have forgotten the cocoa.
  "Fold in the chocolate chips" does;
- the line has no note that splits it: "plus more for dusting";
- no step has a link to it already. Links that are there are never touched.

Only for lines with a food: while a line is still text, nobody knows for certain what it is.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable

from . import cleanup_checks as checks
from . import nots
from .easy_words import _VERBS, is_warning


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# What puts all of it in, when nothing else is said. "Keep", "reserve", "divide" and "wait" are not here.
_ADD = _words("add pour sprinkle drizzle scatter tip spoon top dust put place")
_USE = _ADD | _words("""mix stir combine whisk beat blend fold toss sift rub dissolve heat warm melt fry cook boil simmer saute sauté
    roast bake brown sear grill steam poach braise toast season whip knead crack squeeze spread layer arrange coat brush grease
    dredge marinate mash crush chop cut dice slice mince scramble stir-fry peel grate shred cube wash rinse drain soak soften process pulse blitz
    lay nestle tuck halve sweat wilt work pile throw crumble blanch char""")
_NOT_ADDING = _words("cut rub work fry cook sear brown saute simmer roast boil poach soak coat dredge toast")  # "fry in butter": it is all in the pan
_USE_WITH = _words("serve finish garnish decorate fill stuff deglaze")  # "serve with the rice"; "serve the rice" says nothing
_LATER = _words("remove flip turn return carve discard")  # it is in already
_HOLD = _words("save saving keep keeping reserve reserving hold holding leave leaving retain use using")
_BACK = _words("aside apart later back")  # "put a knob aside"
# How it is: before the name, or how it goes in.
_HOW = _words("""melted softened soft warm warmed cold hot cool cooled chilled thawed beaten whisked chopped diced sliced minced
    grated shredded crushed mashed peeled drained rinsed washed toasted cooked cubed halved quartered sifted large medium small big fresh torn crumbled pitted trimmed seeded smashed salted granulated unsalted all-purpose plain shallow deep wide
    whole ripe finely roughly coarsely thinly lightly freshly slowly gradually gently carefully quickly evenly thoroughly constantly
    well just also then together""")
_THINGS = _words("""bowl pan pot saucepan frypan skillet casserole dish tin tray sheet jug mixer blender processor oven heat bottom top
    surface dough mixture batter sauce soup stew meat pasta water wok griddle vegetables drippings fork whisk masher pitcher jar cavity bird veg""")
_AROUND = _HOW | _THINGS | _words("""the your all it them in into to with and over on onto through at for from low high while until is
    are stirring whisking mixing beating folding cool stand simmer covered pieces chunks strips bite-size bite-sized
    up alongside around under sides side breaking apart occasionally often frequently boiling both topped""") | {",", "&", "@", "§", "§#", ".", "!", "?", ";"}
_IN = _words("combined incorporated dissolved melted blended mixed absorbed")
# "Add milk until smooth" can leave some of it: after "add" and "stir in" only the words above.
_DONE = _IN | _words("""soft softened golden brown browned smooth fluffy creamy pale light fragrant translucent tender crisp thick stiff
    frothy firm warm hot done al dente wilted crumbly""")
_LIKE_THIS = re.compile(r"(?!sweet|salty|empty|pasty|floury)\w{3,}(?:y|ed)(?<!needed)(?<!covered)(?<!coated)(?<!filled)(?<!used)(?<!desired)(?<!finished)")  # "until sandy"
_TOPS = _words("garnish sprinkle dust scatter drizzle sweeten decorate shower dot top brush")
_VERBS_ALL = "|".join(sorted(_USE | _USE_WITH | _LATER | _TOPS | frozenset(_VERBS) | {"set"}, key=lambda v: (-len(v), v)))
_CLAUSE = re.compile(rf"\s*(?:[,;:–]|\band\b|\bthen\b|\bbut\b)\s+(?=(?:(?:and|then|but)\s+)*(?:\w+ly\s+)?(?!brown\s+(?:sugar|rice|[§¤]))(?:{_VERBS_ALL})\b)")
_VERB = re.compile(rf"(?:^|(?<=[,;:–)]\s)|(?<=\band\s)|(?<=\bthen\s)|(?<=\bbut\s)|(?<=ly\s)|(?<=\bbowl\s)|(?<=\bpan\s)|(?<=\bpot\s)|(?<=\bjug\s)|(?<=\bwok\s)|(?<=\bmeanwhile\s)|(?<=\brunning\s))({_VERBS_ALL})\b")
# "Cream the butter", but not "add the milk, cream and salt".
_TO_CREAM = re.compile(r"(^|[,;:]\s+|\b(?:and|then)\s+)cream(?=\s+(?:together|the|in|your|softened|butter|sugar|margarine|shortening)\b)")

_NUMBER = rf"{checks._MIXED}(?:\s*(?:-|–|—|to|or)\s*{checks._MIXED})?"
_HOWS = rf"(?:(?:{'|'.join(sorted(_HOW))})\s+)*"
_BRACKET = rf"(?:\(\s*{_NUMBER}\s*(?:{checks._UNIT_WORDS})\s*\)\s*)?"
_AMOUNT = rf"(?<![\w.,/])({_NUMBER}|an?)\b\s*-?\s*(?:({checks._UNIT_WORDS})\b)?\s*{_BRACKET}(?:of\s+)?"
_OWN_AMOUNT = re.compile(rf"{_AMOUNT}(?:(?:the|your)\s+)?{_HOWS}$")
_OTHER_AMOUNT = re.compile(rf"{_AMOUNT}{_HOWS}§")
_AFTER = _words("last first finally next immediately")  # "add the flour last", but not "add the last flour"
_ONE_OF_THEM = re.compile(r"\b(?:over|on|onto|to|into|in)\s+(?:the\s+)?(?:one|half|first|each)\b(?!\s+(?:layer|bowl|pan|pot|go))")  # "over one tortilla"
_SERVING = re.compile(r"\b(?:(?:just|right)\s+)?(?:(?:before|to|when)\s+serv(?:e|ing)|before\s+\w+ing)\b")
_TO_A_PASTE = re.compile(r"\b(?:in)?to\s+an?\s+(?:(?:smooth|thick|thin|coarse|rough|fine|soft)\s+)?(?:paste|dough|batter)\b")
_OWN_THE = re.compile(rf"\b(?:the|your|all)\s+{_HOWS}$")
_A_THING = re.compile(rf"\b(?:an?|another|the\s+same)\s+(?:(?:mixing|baking|dutch|loaf|cake|frying|roasting|serving|separate|second|clean|deep|heavy|non-stick|nonstick|wide)\s+)*(?={_HOWS}(?:{'|'.join(sorted(_THINGS))})\b)")
_SPANS = [re.compile(x) for x in (  # numbers that say nothing about an ingredient: "@"
    rf"\b(?:one|{_NUMBER}\s*(?:{checks._UNIT_WORDS})|(?:an?|one|1)\s+(?:little|bit|few|ladle|\w+ful))\s+at\s+a\s+time\b|\bone\s+by\s+one\b",
    rf"\b(?:{_NUMBER}|an?|another|(?:a\s+)?few|(?:a\s+)?couple(?:\s+of)?|several)\s*(?:more\s+)?-?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b",
    rf"\b{_NUMBER}\s*(?:°\s*[fc]?|degrees?(?:\s+[fc]\b)?)|\b\d{{2,3}}\s*[fc]\b", rf"\b{_NUMBER}\s*-?\s*(?:inch(?:es)?|cm)\b", r"\b\d+\s*x\s*\d+\b")]
_AT_A_SPAN = re.compile(r"\b(?:about|around|another|at\s+least|up\s+to|half)\s+(?=@)|(?<=@)\s+\d\d(?=\s*(?:[.,;]|$))|(?<=@)\s+(?:more|longer)\b")
# Words that are something to do here, not "some of it": "and rest.", "scoop into a bowl", "fry spoonfuls in the oil".
_TO_DO = [(re.compile(x), y) for x, y in (
    (r"\b(?:un)?till?\b", "until"), (r"\b(?:for\s+|in\s+|during\s+)?the\s+(?:last|final|first)\s+(?:@|minute|hour)", "@"),
    (rf"\b(bake|cook|simmer|roast|boil|fry|chill|rest)\s+(?:for\s+)?{_NUMBER}\s+more(?=\s*(?:[.,;]|$|(?:and|then|until)\b))", r"\1 @"),
    (r"(?:^|(?<=\band\s)|(?<=\bthen\s)|(?<=\bto\s)|(?<=\bit\s)|(?<=\bthem\s)|(?<=\bdough\s)|(?<=\bmeat\s))rest(?=\s*(?:[.;!)]|$|@|for\s+(?:about\s+|at\s+least\s+)?@|,?\s*(?:covered|uncovered|until|while|before)\b))", "wait"),
    (r"(?:^|(?<=\band\s)|(?<=\bthen\s)|(?<=[,;]\s))spoon(?=\s+(?:(?:it|them)\s+)?(?:over|into|onto|on)\b)", "pour"),
    (r"(?:^|(?<=\band\s)|(?<=\bthen\s)|(?<=[,;]\s))scoop(?=\s+(?:into|onto|out|them|it)\b)", "put"),
    (r"(?:^|(?<=\band\s)|(?<=\bthen\s)|(?<=[,;]\s))(fry|cook|drop)\s+(?:(?:heaped|rounded|large|small)\s+)?(?:(?:table|tea)?spoon|ladle)fuls(?=\s+(?:in|into|on|onto)\b|\s+of\s+(?:the\s+)?(?:batter|mixture|dough)\b)", r"\1 it"))]
_INTO_PIECES = re.compile(rf"\binto\s+{_NUMBER}\s+(?:equal\s+|even\s+)?\w+")
# In the rest of the step, and in a note: an amount of something that is not named.
_SOME = (r"\w*spoons?|\w+fuls?|half|halves|thirds?|quarters?|some|the\s+rest|remaining|remainder|reserved?|bit|few|most|parts?|"
         r"portions?|more|extra|additional|little|enough|much|several|couple|excess|left|leftovers?|knobs?|scoops?|need|stop|all\s+of\s+it|it\s+all|everything")
_AN_AMOUNT = re.compile(rf"\d|\b(?:{checks._NUMWORD}|{_SOME}|cups?|tbsp|tsp|ounces?|pounds?|grams?|pinch|dash|ladles?)\b")
_MIXTURE = _words("mixture mix batter dough sauce paste blend marinade dressing filling topping glaze syrup crumbs crumb")
# "1/3 cup (80 ml) of batter": some of what was made, not of an ingredient. Only after the names are hidden: a line can be "pizza dough".
_OF_THE_MIX = re.compile(rf"(?:{_AMOUNT}|\b(?:an?|one|{_NUMBER})\s+(?:{'|'.join(sorted(_HOW))})?\s*(?:scoops?|ladles?|dollops?|\w+fuls?)\s+(?:of\s+)?)(?:(?:the|your)\s+)?{_HOWS}(?=(?:[a-z]+\s+)?(?:batter|dough|mixture)\b)")
_SOME_OTHER = re.compile(rf"\b(?:an?\s+)?(?:{_SOME})\s+(?:of\s+)?(?:the\s+)?{_HOWS}§")
_SPLIT_LINE = re.compile(rf"\b(?:for|divided|separated|plus|use|{_SOME})\b")
# In another step: some of an ingredient that is not named there. "Sprinkle some on top", "top with another handful",
# "scatter the rest of it over"; not "some foil", "cut it in half" or "let it cool a little".
_UNNAMED = re.compile(
    rf"(?:(?<![\w-])(?:some|(?<!\bin )(?<!\bby )half|(?<!\bonce )more|extra|(?<!\bcool a )(?<!\bdown a )(?<!\bthicken a )(?<!\bsoften a )(?:little|bit)|few|another|"
    rf"(?<!\bdrop )(?<!\bheaped )(?<!\brounded )\w+fuls?|knobs?|scoops?|pinch|dash|(?<=\ba )(?:drop|splash|dollop|glug|touch)|thirds?|quarters?|most|plenty|enough|several|couple|additional|excess|leftovers?|remainder|remaining|reserved|(?:the\s+)?rest|"
    rf"what(?:ever)?(?:'s|\s+is)\s+left|(?<!\bin )(?<!\binto )(?:two|three|four|five|six))|(?<![\w.,/]){_NUMBER}\s*(?:{checks._UNIT_WORDS})\b)"
    r"(?:\s+(?:more|extra|half|spoons?|\w+fuls?|cups?|pieces?|knobs?|scoops?|left))*(?:\s+over(?=\s+(?:on|over|to|for)\b))?(?:\s+(?:of\s+)?(?:it|them|that|this))?\s*"
    r"(?:[.,;:!)]|$|(?:and|then|to|into|in|on|onto|over|for|with|until|aside|back|at|if|before|when|while|as|under|around|between|inside|through|across|"
    r"here|now|later|again|first|off|out|is|are|goes?|per|each)\b)")
_THE_REST = re.compile(r"\bingredients?\b|\b(?:everything|all)\s+else\b|\ball\s+the\s+others?\b"  # which ones? "the dry ingredients" can have some of the sugar
                       r"|\bother\s+(?:half|portion)\b(?!\s+of\s+(?:the\s+)?§)|\bextras\b|\byou\s+have\s+left\b|\bwhat\s+remains\b|\bthe\s+last\s+of\b|\brepeat(?:ed|ing)?\b(?![^.;!?]*\b(?:batter|dough|mixture|side)\b)|\bsame\s+(?:again|way|as|amount)\b|\bdo\s+the\s+same\b|\bas\s+(?:above|before)\b|\blikewise\b"
                       r"|(?:@|\b(?:second|third|another|next|last|final))\s+(?:layer|batch)\b|\blayering\b|\balternat\w+")
_MIX = "|".join(sorted(_MIXTURE))
_WET_INTO_DRY = re.compile(r"\b(?:add|pour|fold|stir|mix|whisk|tip)\b[^.;]*\b(?:wet|dry)\b[^.;]*\b(?:into|to|with|and)\b[^.;]*\b(?:wet|dry)\b(?:\s+(?:ingredients?|ones?))?")
# "Press a few chips on top": a food by a word that we do not know. Not "some foil", "another bowl".
_FEW_THINGS = re.compile(rf"\b(?:a\s+few|a\s+couple\s+of|some|extra|more|another|(?:a|the)\s+(?:last|final))\s+(?:of\s+)?(?:the\s+|your\s+)?{_HOWS}"
                         rf"(?!(?:{'|'.join(sorted(_THINGS | _HOW | _MIXTURE))}|{checks._UNIT_WORDS}|foil|paper|parchment|ice|times?|holes|slits|cuts|batches|side|towels?|space|room|heat|steam|"
                         r"than|or|if|and|then|to|into|in|on|onto|over|for|with|until|of|the|at|as|when|while|before)\b)[^\W\d_]")
_TOPPING = re.compile(r"(?<!\bthe )(?<!\ba )(?<!\bof )(?<!\bon )(?<!\bfrom )\b(garnish\w*|sprinkl\w+|dust(?:ed|ing)?|scatter\w*|drizzl\w+|sweeten\w*|decorat\w+|shower|dot|top(?:ped)?|"
                      r"brush(?:ed|ing)?|finish\w*(?:\s+off)?(?=\s+with\b))(?![\w'-])(?!\s+(?:of|rack|shelf|side|down|up)\b)")
_WITH_A_MIXTURE = re.compile(rf"\s+(?:[\w§'-]+\s+){{0,4}}?with\s+(?:[\w§'-]+\s+){{0,3}}?(?:{_MIX})\b")
_THE_MIXTURE = re.compile(rf"\s+(?:the\s+|your\s+)?(?:[\w§'-]+\s+){{0,2}}?(?:{_MIX})\b")
_PUT_IN = re.compile(r"\b(?:add|throw|pour|(?:stir|fold|mix|toss|beat|whisk|blend|tip|work|swirl)\s+(?:in|through))\b(?!-)(.*?)"
                     r"(?=[.,;:!()]|$|\b(?:in|to|into|on|onto|over|with|until|and|then|for|at|while|when|if|as|from|by|so|just|before|after|per)\b)")
_KNOWN = _THINGS | _MIXTURE | _words("it them all back water ice cubes veg veggies lid through together well again @")
_KIND_ALL, _GROUPS = (re.compile(r"\b(?:add|stir|top|garnish|scatter|sprinkle|finish|fold|drizzle|toss|mix|pour)\b[^.;]*?\b(" + x) for x in (r"nuts|herbs|spices|greens|cheeses)\b", r"seasonings|aromatics|garnishes|toppings)\b"))
# What a phrase like "add the noodles, beans and chips" adds: up to the first word that begins something else.
_LIST_END = re.compile(r"[.;:!?()]|\b(?:in|to|into|on|onto|over|with|until|then|for|at|while|when|if|as|from|by|so|just|before|after|through|across|around|between|per)\b")
_LIST = re.compile(r"[,&]|\b(?:and|or|plus)\b")
_OTHER_HALF = re.compile(r"(\bhalf\s+(?:of\s+)?(?:the\s+)?[\w§]+[^.;]*?\b)(?:repeat\s+with\s+)?(?:the\s+)?(?:other\s+half|rest|remaining\s+half)\b(?!\s+of\b)")  # of the same
_WITH = re.compile(r"\bwith\b")
_BOTH = re.compile(r"\bboth\s+(?:the\s+)?(\w+)")  # "both sugars"
_OVER = r"\b(?:sprinkle|scatter|drizzle|stir|fold|toss|spoon|pour)\s+((?:over|on|onto|through)\s+)?(?:the\s+|your\s+)?"  # and the name
_ONTO = re.compile(r"\s+(?!over\b|on\b|onto\b|in\b|into\b|across\b|around\b)[^.;:]*?\b(?:over|on|onto|into|in|across|around)\b")
_SOME_WORD = re.compile(rf"(?:{_SOME}|of|both|{checks._NUMWORD}|{checks._UNIT_WORDS})$")
# "Whisk the sugar and milk and drizzle over the cake", "stir in the cream, saving a little for the top": of what was just named.
_MADE = re.compile(r"^(?:\w+ly\s+)?(?:(?:mix|combine)\b[^§]*§|(?:whisk|melt|blend|crush|crumble|chop|grate)\b)[^§]*§")
_OVER_IT = re.compile(r"^(?:then\s+)?(?:\w+ly\s+)?(?:sprinkle|drizzle|scatter)\s+(?:it\s+|them\s+)?(?:over|on|onto)\b(?!.*\bwith\b)")
_KEEP_SOME = re.compile(rf"\b(?:sav(?:e|ing)|reserv(?:e|ing)|keep(?:ing)?|leav(?:e|ing)|hold(?:ing)?\s+back)\s+(?:back\s+)?(?:about\s+)?(?:an?\s+|{_NUMBER}\s*)?"
                        rf"(?:some|half|few|little|bit|\w+ful|{checks._UNIT_WORDS})(?:\s+of\s+(?:it|them))?(?=\s*(?:[.,;)]|$|(?:for|to|aside|back)\b))")
# One word can mean foods that do not have it in their name: the cheese is the cheddar.
_KINDS = """cheese: cheddar parmesan parmigiano parm pecorino romano mozzarella feta gruyere gouda brie swiss provolone ricotta mascarpone halloumi paneer stilton
    emmental asiago manchego monterey jack colby camembert gorgonzola roquefort havarti fontina burrata cotija queso velveeta edam comte raclette muenster
    quark padano leicester wensleydale taleggio jarlsberg oaxaca lancashire scamorza boursin gloucester limburger; nut: brazil walnut pecan almond hazelnut cashew pistachio peanut macadamia pine pignoli chestnut filbert; noodle: pasta spaghetti ramen udon soba
    vermicelli linguine fettuccine tagliatelle lasagna lasagne macaroni penne rigatoni fusilli orzo farfalle rotini ziti pappardelle; bean: chickpea
    garbanzo edamame cannellini kidney pinto lentil haricot borlotti pea; onion: shallot scallion leek chive; tomato: passata marinara; broth: stock
    bouillon consomme; stock: broth bouillon consomme; cream: half-and-half creme mascarpone; milk: buttermilk half-and-half cream; sugar: demerara
    turbinado muscovado jaggery honey piloncillo; chip: crisp tortilla dorito frito chocolate; chocolate: cocoa chip; meat: beef pork lamb chicken turkey
    veal sausage bacon ham steak; chicken: breast thigh drumstick wing poultry; beef: steak chuck brisket mince sirloin roast; pork: bacon ham pancetta
    guanciale prosciutto sausage tenderloin; sausage: chorizo andouille kielbasa salami pepperoni bratwurst hot; fish: salmon cod tuna tilapia halibut trout haddock
    anchovy; shrimp: prawn; mushroom: cremini shiitake portobello porcini chanterelle button; potato: yam russet yukon; pepper: jalapeno chili chile
    chilli capsicum poblano serrano peppercorn cayenne paprika; chili: jalapeno pepper chile chilli cayenne serrano; rice: basmati jasmine arborio
    risotto; wine: sherry burgundy merlot champagne prosecco port marsala vermouth mirin; beer: ale lager stout; vinegar: balsamic; mustard: dijon;
    lettuce: romaine iceberg arugula rocket; squash: zucchini courgette pumpkin butternut; bread: baguette brioche ciabatta sourdough toast loaf roll bun;
    crumb: panko breadcrumb cracker; raisin: sultana currant; berry: strawberry blueberry raspberry blackberry cranberry currant; oil: ghee shortening
    lard fat; butter: margarine ghee; syrup: honey molasses treacle agave; flour: cornstarch cornflour semolina; corn: maize polenta hominy; cabbage: slaw
    kale; yolk: egg; citrus: lemon lime orange grapefruit; jam: preserve jelly marmalade; preserve: jam jelly marmalade;
    sauce: sriracha tabasco ketchup mayo mayonnaise soy tamari teriyaki hoisin worcestershire pesto salsa harissa gochujang sambal gravy tahini;
    herb: basil parsley cilantro coriander dill mint thyme rosemary sage oregano chive tarragon marjoram bay scallion; sprig: basil parsley cilantro dill mint thyme rosemary;
    spice: paprika cumin cinnamon turmeric coriander cardamom nutmeg allspice cayenne chili chilli curry masala fennel mustard ginger pepper oregano
    powder flake saffron sumac zaatar anise; green: spinach kale chard arugula rocket lettuce cabbage collard scallion chive leek herb parsley cilantro watercress"""
_WIDE = _words("cheese nut herb spice green citrus bean noodle fish berry")  # "top with cheese" can also mean a line with a name on no list here
_PLAIN_FOODS = _words("""salt water lemon lime orange apple pear carrot celery ginger soda baking oat vanilla extract cocoa coffee espresso cucumber avocado pea juice zest
    broccoli cauliflower asparagus fennel beet radish turnip aubergine eggplant courgette capers olive anchovy mayo mayonnaise ketchup tahini miso paste sauce puree
    lard ghee jam gelatin tortilla shell bun cracker wrap pita dough pastry crust ladyfinger pickle mango pineapple peach plum cherry grape date fig coconut
    tofu tempeh lamb veal duck beef mince egg white cream half-and-half buttermilk sprout marshmallow stick rib stalk cube heart seed clove""")
# The last word of a longer name, when no other line can be meant by it: "the noodles" are the egg noodles. Only words that are
# never a part of something (juice, leaves), something that is made (sauce, cookies) or on no list although it is used (oil, pepper).
_ALONE = _words("""noodles broth stock beans lentils chickpeas olives onion onions tomatoes tomato vinegar mustard paprika wine beer chips marshmallows breadcrumbs
    macaroni spaghetti rice potato potatoes carrots peas corn mushrooms spinach cabbage lettuce kale broccoli beef pork lamb turkey chicken sausage sausages bacon ham
    salmon tuna shrimp shrimps prawns steak steaks honey syrup yeast oats raisins cranberries blueberries strawberries raspberries cherries apples pears bananas peaches milk
    yogurt parmesan cheddar mozzarella feta cheese basil oregano thyme parsley cilantro cinnamon ginger garlic cumin sugar flour eggs egg tofu buns shells yolks yolk tortillas almonds
    walnuts pecans peanuts brandy cucumber zucchini seasoning soda""")
_EVERYTHING = re.compile(r"\beverything\b|\ball\s+of\s+it\b|\bit\s+all\b")
_SEASON = re.compile(r"\b(?:season\w*|to\s+taste|salted\s+(?:boiling\s+)?water)\b")  # with salt and pepper, also when it does not say so
_LINE_AMOUNT = re.compile(rf"^\W*{_NUMBER}\s*-?\s*(?:(?:heaped|heaping|level|scant|rounded|generous)\s+)?(?:{checks._UNIT_WORDS})\b")
_UNIT_DOT = re.compile(rf"\b({checks._UNIT_WORDS})\.(?=\s)", re.I)
# Words that say little: "flour" can only be the all-purpose flour when there is no other flour.
_KIND = _words("""unsalted salted all-purpose plain granulated white brown light dark caster kosher sea table olive vegetable extra
    virgin extra-virgin whipping large medium small fresh ground black heavy whole red yellow green ripe boneless skinless frozen""")
# "Stir in the carrots and half the pecans": that is about the pecans. Only after the name, "half the pecans and carrots" can be both.
_SOME_OF_OTHER = re.compile(rf"(?:,|&|\b(?:and|with|plus))\s+(?:the\s+)?(?:{_AMOUNT}|(?:about\s+)?(?:an?\s+)?(?:half|some|most|rest|remaining|reserved|remainder|little|bit|few|more|extra|splash|dollop|glug|drizzle|\w+ful|thirds?|quarters?)\s+(?:of\s+)?)"
                            rf"(?:(?:the|your)\s+)?{_HOWS}(?:§#?|(?:{'|'.join(sorted(_THINGS | _MIXTURE))})\b)")
_A_PIECE_OF = re.compile(r"§\s+(?:juice|zest|wedges?|slices?|leaves|yolks?|whites?|cloves?|sprigs?|stalks?|cubes?|florets?)\b")  # "lime juice" is about the lime
# "The dry ingredients". What can be in both groups (sugar, salt, vanilla) and every food that we do not know counts for both.
_GROUP = re.compile(r"\b(?:(dry|wet|liquid)\s+(?:and|&|or)\s+(?:the\s+)?)?(dry|wet|liquid)\s+ingredients?\b(?:\s+(?:mixture|mix)\b)?")
_GROUP_WORD = re.compile(r"\b(?:dry|wet|liquid)\b", re.I)
_GROUP_LIST = re.compile(r"\b(?:the\s+|your\s+|all\s+)*(?:dry|wet|liquid)\s+ingredients\s*(?::\s*([^().;:!?]+)|\(([^().;:!?]+)\))")  # "the dry ingredients (flour and salt)"
_MEAT = _words("chicken beef pork lamb turkey salmon shrimp prawns")
_NEVER_DRY = _MEAT | _words("""butter margarine egg eggs milk buttermilk cream half-and-half yogurt water oil lard ghee juice vinegar extract honey syrup molasses treacle
    broth stock wine beer mayonnaise ketchup applesauce sauce""")
_CAN_BE_DRY = re.compile(r"\b(?:dry|dried|powder(?:ed)?|instant|granul\w+|malt(?:ed)?|mix|dehydrated|bouillon|cubes?|crystals|substitute|replacer)\b")  # "milk powder"
_FLOUR = re.compile(r"(?:^|\s)flour$|^baking powder$")  # never wet
_DRY = _words("""flour sugar salt powder soda cocoa oats cornstarch cornflour starch cornmeal polenta semolina yeast cinnamon nutmeg ginger allspice cloves cardamom cumin
    paprika turmeric cayenne pepper seasoning spice oregano thyme flakes meal bran coconut almonds walnuts pecans""")
_WET = _NEVER_DRY - _MEAT | _words("vanilla sugar salt")
_TOGETHER = _words("whisk mix stir combine sift blend beat put place")
_OWN_BOWL = re.compile(r"\baside\b|\b(?:another|separate|second|other|large|medium|small|mixing|clean|different)\s+(?:\w+\s+)?(?:bowl|jug|pan|saucepan|pot)\b|\bmixer\b|"
                       r"^\W*(?:(?:then|meanwhile|\w+ly)\W+)*(?:cream|beat|whisk|melt|heat|preheat|warm|grease|line|mash|mix|combine|blend|separate)\b(?!\s+(?:in|into|through|it|them)\b)")
_USED_UP = re.compile(r"\b(?:dredg|dip|coat|roll|press|knead|sprinkl|brush|fry(?!ing\s+pan)|fried|crust)\w*|\bbak(?:e|ed|ing)\b(?!\s+(?:sheet|tray|dish|tin|pan|paper|parchment))|"
                      r"(?:§|\b(?:dry|flour|sugar|oat|spice))\s+mix(?:ture)?\b|"
                      r"\b(?:for|make|prepare)\s+the\s+(?:\w+\s+)?\w+\s*[.:;,]|^(?:\w+\s+){0,3}\w+:")  # or it goes on with the glaze
_INTO_IT = re.compile(r"\b(?:to|into|in|over|with|through|onto)\s+(?:the\s+|your\s+)?$")
_BOWL = r"(?:\w+\s+){0,2}(?:bowl|jug|pan|dish|processor|blender|jar)\b"
_TO_THE_REST = re.compile(rf"\s*(?:into|over|through|to\s+the)\s+(?!(?:an?\s+|the\s+)?{_BOWL})")
_NOT_THE_GROUP = re.compile(rf"\W*(?:for|except|but|minus|without|from|of|on|listed|plus|above|below)\b|[^.;]*?\b(?:to|in|into)\s+(?:an?|one|another)\s+{_BOWL}")
_SOME_OF_THEM, _REST_OF_THEM = (re.compile(rf"\b(?:{x})\s+(?:of\s+)?(?:the\s+|your\s+)?$") for x in ("half|third|quarter|some", "remaining|rest"))
_UNTIL_THEY = re.compile(r"\b(?:until|till)\s+(?:just\s+)?(?:all\s+)?(?:of\s+)?(?:the\s+)?$")
_ARE_IN = re.compile(r"\s*(?:are|is|have\s+been|disappear)\b(?!\s+(?:\w+ly\s+|all\s+)?(?:added|in|used|gone)\b)")  # "until the dry ingredients are moistened" adds nothing
_DRY_MIX = re.compile(r"\b(?:wet|dry)\s+(?:mixture|mix)\b")
_ALSO_A_GROUP = re.compile(r"\b(?:the\s+)?(wet|dry|liquid)\s+(?:mixture|mix|ones?|parts?|stuff|things)\b|\bthe\s+(wet|dry|liquids?)(?=\s*(?:[.,;:!?)]|$|(?:and|or|then|to|into|in|with|on|over|until|together|first|last|next)\b))")
_ITEM = rf"(?:the\s+)?{_HOWS}§#?"
_ONLY_NAMES = re.compile(rf"\s*(?:(?:whisk|mix|stir|combine|sift)\s+(?:together\s+)?)?{_ITEM}(?:(?:\s*,\s*(?:and\s+)?|\s+(?:and|&)\s+){_ITEM})+(?:\s+(?:together\s+)?in(?:to)?\s+(?:the\s+)?{_BOWL})?\s*")
_FROM_TO = re.compile(r"§#?\s*(?:through|thru|to|until|till|[-–—])\s*(?:the\s+)?§")  # "flour through salt": also what is between them
# On top, or in the tin: when the list of the dry ingredients forgot the cocoa, "dust with cocoa powder" can be what is left of it.
_ON_TOP = _words("dust sprinkle scatter drizzle shower top garnish decorate finish serve coat dredge roll press shake spread brush grease grate line fill stuff")
_ON_IT = re.compile(r"\b(?:dusted|sprinkled|scattered|topped|garnished|tops?)\b|\b(?:to|before)\s+(?:serve|serving|finish|garnish|decorate)\b|"
                    r"\b(?:over|on|onto)\b(?!\s+(?:an?\s+|the\s+)?(?:(?:very\s+)?(?:low|medium|high|gentle)|heat|stove|hob)\b)|\bsift\b(?!\s+(?:in|together)\b)")
_WITH_IT = re.compile(r"\W*(?:sprinkle|dust|scatter|drizzle)\s+(?:(?:it|them|this|the\s+(?:mixture|mix))\s+)?(?:over|on|onto)\b|\W*(?:roll|coat|dredge)\b.*\bin\s+(?:it|this|the\s+(?:mixture|mix))\b")
_SEPARATELY = re.compile(r"\b(?:separate(?:ly)?|another|one|each|own|different|two)\b")
# Two words for one food: a step can say the other one.
_ALSO = [_words(x.replace(" ", "_").replace("|", " ")) for x in (
    "green onion|scallion|spring onion", "powdered sugar|icing sugar|confectioners' sugar", "parmesan|parmesan cheese|parmigiano|parmigiano-reggiano|parm",
    "chickpea|garbanzo bean|garbanzo", "chocolate chip|choc chip", "cilantro|fresh coriander|coriander leaf", "eggplant|aubergine",
    "zucchini|courgette", "feta|feta cheese", "cheddar|cheddar cheese", "mozzarella|mozzarella cheese", "cocoa|cocoa powder", "basil|basil leaves",
    "arugula|rocket", "soy sauce|soy", "tamarind paste|tamarind", "miso paste|miso", "cornstarch|cornflour|corn starch", "baking soda|bicarbonate of soda|bicarb", "shrimp|prawn", "heavy cream|double cream|whipping cream")]
_PIECE = _words("clove cloves breast breasts thigh thighs fillet fillets stalk stalks")  # "garlic clove" is the garlic


_NO_ACCENTS = str.maketrans("éèêëñçáàâäíîóôöúûü", "eeeencaaaaiiooouuu")


def _plain(text: str) -> str:
    text = re.sub(r"(?<=\d)\s*T\b", " tbsp", checks._clean(text))  # before the capital is gone: "t" is a teaspoon
    return re.sub(checks._A_UNIT + ")", "1 ", " ".join(text.replace("’", "'").lower().translate(_NO_ACCENTS).replace("yoghurt", "yogurt").split()))


def _sentences(text: str) -> list[str]:
    text = _UNIT_DOT.sub(r"\1", checks._clean(text))
    return [_plain(s) for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


def _no_spans(text: str) -> str:
    """Without "5 minutes more", "2 more minutes"."""
    for span in _SPANS:
        text = span.sub("@", text)
    text = _AT_A_SPAN.sub("", text)
    for span, word in _TO_DO:
        text = span.sub(word, text)
    return text


def _names(line: dict) -> tuple[set[str], set[str]]:
    """How a step can name this line: by its full name, or by a shorter one ("flour")."""
    food = line.get("food") or {}
    full = {n for key in ("name", "pluralName") if re.fullmatch(r"[^\W\d_][^\d_,()/;:.]*", n := _plain(food.get(key) or ""))}
    short = set()
    for name in full:
        words = name.split()
        while len(words) > 1 and words[0] in _KIND:
            words = words[1:]
        if len(words) > 1 and words[-1] in _PIECE or words == ["vanilla", "extract"]:
            words = words[:-1]
        short.add(" ".join(words))
        for same in _ALSO:
            if same & {n.replace(" ", "_") for n in (name, name.removesuffix("s"))}:
                short |= {n.replace("_", " ") for n in same}
    return full, short - full


def _find_names(names: set[str]) -> re.Pattern | None:
    """The names as whole words, one or more of them: "egg", "eggs"; not "eggplant", "egg-free"."""
    every = names | {n[:-1] for n in names if n.endswith("s") and len(n) > 3} | {n[:-1] + "ies" for n in names if n.endswith("y")}
    if not every:
        return None
    every = "|".join(re.escape(n) for n in sorted(every, key=lambda n: (-len(n), n)))
    return re.compile(rf"(?<![\w'-])(?:{every})(?:e?s)?(?![\w'-])")


def _same(name: str, others: set[str]) -> bool:
    return any(_find_names({name}).fullmatch(o) or _find_names({o}).fullmatch(name) for o in others)


def _line_text(line: dict) -> str:
    food = line.get("food") or {}
    return _plain(" ".join(x or "" for x in (food.get("name"), food.get("pluralName"), *(line.get(k) for k in ("note", "originalText", "display")))))


def _in_parts(line: dict) -> bool:
    """"plus more for dusting", "use 1/2 in the batter". A size in brackets is the whole line again: "(240 ml)"."""
    food = line.get("food") or {}
    names = [_plain(food.get(key) or "") for key in ("name", "pluralName")]
    if any(re.search(r"\b(?:for|divided|separated|plus|more|use)\b", n) for n in names):
        return True
    for key in ("display", "originalText"):  # without "2 tablespoons" at the start, and without the name: "extra-virgin olive oil"
        text = _LINE_AMOUNT.sub("", _plain(line.get(key) or ""))
        for n in sorted(filter(None, names), key=len, reverse=True):
            text = text.replace(n, "§")
        if _SPLIT_LINE.search(re.sub(r"\bextra[ -]virgin\b", "", text)):
            return True
    note = re.sub(rf"\(\s*{_NUMBER}\s*(?:{checks._UNIT_WORDS})\s*\)", "", _plain(line.get("note") or ""))
    for span in _SPANS:
        note = span.sub("", note)
    return bool(_AN_AMOUNT.search(note) or _SPLIT_LINE.search(note))


def _in_a_mixture(after: str) -> bool:
    """"the butter and sugar mixture": that is what was made of it."""
    last = ""
    for word in re.findall(r"[\w§'-]+|[^\s\w]", after):
        if word in _MIXTURE:
            return last not in ("and", "then", "&", ",", "/")  # "add the sugar and mix"
        last = word
        if word not in ("and", "or", ",", "/", "&") and (word in checks.FILLER or not (word[0].isalpha() or word[0] == "§")):
            return False
    return False


def _harmless(text: str, more: frozenset[str] = frozenset()) -> bool:
    return all(word in _AROUND or word in more for word in re.findall(r"§#?|@|[^\W§]+(?:['-]\w+)*|[^\s\w]", text))


def _is_all(value: str, unit: str | None, line: dict) -> bool:
    quantity, own = line.get("quantity"), line.get("unit") or {}
    units = {checks._unit(u) for key in ("name", "pluralName", "abbreviation") if (u := own.get(key))}
    values = (1,) if value in ("a", "an") else checks._range_key(value)
    return bool(quantity and len(values) == 1 and values[0] is not None and abs(float(values[0]) - float(quantity)) < 0.01
                and (checks._unit(unit) in units if unit else not units))


def _all_goes_in(verb: str, before: str, after: str, line: dict) -> bool:
    """One clause: "add | the melted | BUTTER | to the pan"."""
    if re.search(r"§\s*$", before) or re.match(r"\s*§", after):
        return False  # peanuts and butter in the list, and the step says "peanut butter"
    if (word := re.match(r"\s+(\w+)", after)) and word.group(1) in _THINGS:
        return False  # "the pasta water", "the chicken soup"
    if _ONE_OF_THEM.search(after):
        return False
    if re.search(rf"\bboth\s+(?:the\s+)?{_HOWS}$", before):
        return False  # "both sugars"
    after = _SOME_OF_OTHER.sub(" and §", _SERVING.sub("@", after))
    if verb not in _ADD:
        after = _TO_A_PASTE.sub("@", after)
    before, after = (_A_THING.sub("the ", _OTHER_AMOUNT.sub("§#", x)) for x in (before, after))
    own = _OWN_AMOUNT.search(before)
    if own and (not _is_all(own.group(1), own.group(2), line) or not own.group(2) and re.search(r"\bof\b", own.group(0))):
        return False  # "2 of the eggs" also when there are 2
    if not own and "§#" in before and not _OWN_THE.search(before):
        return False  # "2 tablespoons butter and sugar"
    adding = verb in _ADD or verb not in _NOT_ADDING and re.match(r"\s+in\b", before)
    words, _, until = after.partition(" until ")
    if not adding:
        until = re.sub(r"[^\W\d_]+", lambda m: "well" if _LIKE_THIS.fullmatch(m.group(0)) else m.group(0), until)
    return _harmless(before[:own.start()] if own else before) and _harmless(words, _AFTER) and _harmless(until, _IN if adding else _DONE)


def _about_a_part(rest: str) -> bool:
    """Can anything else in the step be about some of it? "Keep a few spoons back for the top"."""
    rest = re.sub(r"\bladle\s+(?=(?:(?:the\s+)?\w+\s+)?(?:into|over)\b)", "pour ", rest)
    rest = _INTO_PIECES.sub("@", _SOME_OTHER.sub("§", _OTHER_AMOUNT.sub("§", rest)))
    return bool(_AN_AMOUNT.search(rest)) or any(
        set(re.findall(r"\w+", clause)) & (_HOLD | _BACK) and not _harmless(clause, _HOLD | _BACK | _DONE | _USE | _LATER | {"rest", "a", "set", "push"}) for clause in _CLAUSE.split(rest))


def _bare(text: str) -> set[str]:
    """The words without their endings, so that "tomatoes" is "tomato"."""
    return {_stem(w) for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", text)} | {_stem(w) for w in re.findall(r"[^\W\d_]+", text)}


def _stem(word: str) -> str:
    word = word.rstrip("s")
    return word[:-2] + "y" if word.endswith("ie") else word.rstrip("e")


_KIND_NAMES = re.findall(r"(\w+):", _KINDS)
_STIR_IN = re.compile(r"\bstir\s+(?:in|through)\b|\b(?:more|extra)\b")
_FOODS = {_stem(w) for w in _ALONE | set(_KIND_NAMES)}
_WHILE = re.compile(r"\b(?:until|while|when|once|if|before|after|as)\b")
_IN_PLACE = _LATER | _words("simmer boil reduce stir cook bubble season taste bring thicken heat drain strain let")  # done to what is in already
_NOT_A_FOOD = checks.FILLER | _words("not except without less minus optional taste needed desired divided separated free substitute replacement alternative instead choice any other like each every reduced")
_OF_KIND = {_stem(kind.strip()): _bare(rest) for kind, rest in (x.split(":") for x in _KINDS.split(";"))}
_ON_A_LIST = _FOODS | {_stem(w) for w in _PLAIN_FOODS}.union(*_OF_KIND.values())


def _can_mean(word: str, texts: list[set[str]], exact: bool = False) -> set[int]:
    """The lines that a word can mean. Not ``exact``: also "walnuts" for "nuts" and the like."""
    stem = _stem(word)
    also = _OF_KIND.get(stem, set()) | {stem}
    wide = not exact and word.rstrip("s") in _WIDE and "?" in set().union(*texts)
    return {n for n, words in enumerate(texts) if words & also or wide and "?" in words or not exact and len(stem) > 2 and any(w.endswith(stem) for w in words)}


def _phrases(text: str) -> list[tuple[str, ...]]:
    """What a list adds, one tuple for each thing: the words that we do not know. Empty: nothing that matters."""
    end = _LIST_END.search(text)
    out = []
    for item in _LIST.split(text[:end.start()] if end else text):
        words = re.findall(r"[^\W\d_][\w'-]*|[§@]", item)
        if words:
            out.append(() if "§" in words or words[-1] in _KNOWN else tuple(w for w in words if w not in _AROUND | _KIND | {"a", "an"} and not _SOME_WORD.match(w)))
    return out


_ANYTHING = ("*",)


def _their_words(full: set[str]) -> set[str]:
    """The words of a name that can say it alone next to another ingredient: "yolks", "cocoa", and "cheese" for the cheddar."""
    own = {w for n in full for w in re.findall(r"[^\W\d_]{3,}", n)}
    kinds = {kind for kind in _KIND_NAMES if _OF_KIND[_stem(kind)] & {_stem(w) for w in own}}
    return {w for w in own | kinds if w not in _AROUND | _KIND | _HOLD | _BACK | _MIXTURE | _NOT_A_FOOD and not _SOME_WORD.match(w) and not re.fullmatch(_VERBS_ALL, w)}


def _unnamed(text: str, every: re.Pattern | None) -> tuple[set[tuple[str, ...]], set[str], set[str]]:
    """What this step uses and does not name in a way we know: "press a few chips in", "garnish with the herbs". Turned round
    like the rest: what is not known counts. First the phrases that must be found in the list, or they can be anything
    ("sprinkle some on top" always can); then words that only matter when they are in the list; then those that only matter as the
    last word of a name: "serve with extra sauce"."""
    out: set[tuple[str, ...]] = set()
    maybe: set[str] = set()
    again: set[str] = set()
    named = False  # just before, in this step
    for sentence in _sentences(text):
        sentence = _no_spans(_TO_CREAM.sub(r"\1beat", sentence))
        maybe |= set(_BOTH.findall(sentence))
        sentence = _OF_THE_MIX.sub("the ", _WET_INTO_DRY.sub("", every.sub("§", sentence) if every else sentence))
        sentence = _KEEP_SOME.sub(lambda m: "@" if named or "§" in sentence[:m.start()] else m.group(0), sentence)
        named = "§" in sentence
        sentence = _OTHER_HALF.sub(r"\1@", sentence)
        if any(x.search(sentence) for x in (_THE_REST, _UNNAMED, _GROUPS)):
            return {_ANYTHING}, set(), set()
        out |= {(m.group(1),) for m in _KIND_ALL.finditer(sentence)}
        for m in _FEW_THINGS.finditer(sentence):
            out |= set(filter(None, _phrases(sentence[m.start():m.start() + 200])[:1])) or {_ANYTHING}
        last = ""
        for clause in _CLAUSE.split(sentence):
            used = _WHILE.split(clause)[0]  # "serve with the nuts", "cook the cheese": it can be the walnuts, the cheddar
            verbs = {v.group(1) for v in _VERB.finditer(used)}
            if not verbs or verbs & (_USE | _USE_WITH):
                maybe |= {w for w in re.findall(r"[^\W\d_]+", used) if _stem(w) in _FOODS}
            if not verbs or verbs - _IN_PLACE or _STIR_IN.search(used):
                again |= set(re.findall(r"[^\W\d_]+", used))
            for m in _TOPPING.finditer(clause):
                after = clause[m.end():]
                loose = m.group(1)[:4] in ("spri", "scat", "driz")
                w = _WITH.search(after)
                maybe |= set(re.findall(r"[^\W\d_]+", after))
                goes_on = after[w.end():] if w else after if loose or _ONTO.match(after) else ""  # "top the noodles" does not say with what
                made = _THE_MIXTURE.match(after) or _OVER_IT.match(clause) and _MADE.match(last)
                if "§" not in goes_on and not _WITH_A_MIXTURE.match(after) and not (loose and made):
                    out |= set(filter(None, _phrases(goes_on) if w or _ONTO.match(after) else [])) or {_ANYTHING}
            for m in _PUT_IN.finditer(clause):
                things = _phrases(clause[m.start(1):]) if m.group(1).strip() else []
                if any(things) and re.search(r"\bthrough$", clause[:m.start(1)]) and not re.match(r"\s*(?:half|some|most|the\s+(?:rest|remaining))\b", m.group(1)):
                    return {_ANYTHING}, set(), set()
                out |= set(filter(None, things))
            last = clause
    return out, maybe - _AROUND - _KNOWN - _KIND, again - (_AROUND - _THINGS)


def _unsure(text: str, every: re.Pattern | None, named: list[set[str]], texts: list[set[str]], last: list[set[str]]) -> set[int]:
    """The lines that a step can use without naming them in a way we know. ``named``: the words of the names, ``texts``: of all of
    the line, ``last``: only the last words of the names."""
    out, maybe, again = _unnamed(text, every)
    if any(not _can_mean(w, named, exact=True) for phrase in out for w in phrase):
        return set(range(len(texts)))
    return {n for w in {w for phrase in out for w in phrase} | maybe for n in _can_mean(w, texts)} | {n for w in again for n in _can_mean(w, last)}


def _said(text: str, name: re.Pattern, others: re.Pattern, line: dict, theirs: re.Pattern | None, unsure: Callable[[str], bool]) -> set[str]:
    """What the places in a step that name this line say: "all" of it goes in, it is in already ("later"), or "no":
    anything else."""
    food = line.get("food") or {}
    several = not line.get("unit") and line.get("quantity") not in (None, 0, 1) and food.get("pluralName")
    one = _plain(food.get("name") or "") if several and several != food.get("name") else None  # "beat the egg", and there are 3
    sentences = []
    for sentence in _sentences(text):
        sentence = _TO_CREAM.sub(r"\1beat", sentence)
        sentence = _no_spans(sentence)
        # longest first, so that "brown sugar" is not read as "sugar" when both are there
        sentence = others.sub(lambda m: m.group(0) if name.fullmatch(m.group(0)) else "§", sentence)
        if theirs:
            sentence = "".join(x if name.fullmatch(x) else theirs.sub("§", x) for x in re.split(f"({name.pattern})", sentence))
        sentence = _A_PIECE_OF.sub("§", sentence)
        sentences.append(_OF_THE_MIX.sub("the ", name.sub(lambda m: "one ¤" if m.group(0) == one else "¤", sentence)))
    out: list[str] = []
    for n, sentence in enumerate(sentences):
        for m in re.finditer("¤", sentence):
            before, after = sentence[:m.start()], sentence[m.end():]
            end = _CLAUSE.search(after)
            if _in_a_mixture(after[:end.start()] if end else after):
                continue
            if not (verbs := list(_VERB.finditer(before))):
                out.append("no")  # also "butter the pan": some of it goes there
                continue
            verb = verbs[-1]
            inside, rest = after[:end.start()] if end else after, after[end.start():] if end else ""
            whole = f"{before[verb.start():]}§{inside}".replace("¤", "§")
            made = whole + rest if end and _MADE.match(whole) and _OVER_IT.match(after[end.end():]) else rest  # "mix the sugar and cinnamon and sprinkle over"
            rest = " . ".join([*sentences[:n], before[:verb.start()], made, *sentences[n + 1:]]).replace("¤", "§")
            if verb.group(1) == "grate" and re.search(r"\b(?:lemon|lime|orange)\b", _plain(food.get("name") or "")):
                out.append("no")  # that is the zest
            elif verb.group(1) in _LATER:
                out.append("later")
            elif ((verb.group(1) in _USE or verb.group(1) in _USE_WITH and _WITH.search(before[verb.end():])) and not checks._NOT_RE.search(before) and not re.search(r"\b(?:if|unless|optional\w*|for\s+(?:an?|extra|more|added))\b", before)
                  and _all_goes_in(verb.group(1), before[verb.end():].replace("¤", "§"), inside.replace("¤", "§"), line) and not _about_a_part(rest)
                  and not unsure(rest)):
                out.append("all")
            else:
                out.append("no")
            if "no" in out or out.count("all") > 1:  # sugar twice in one step: some of it each time
                return {"no"}
    return set(out)


def _can_be(kind: str, line: dict) -> bool:
    """Can this line be one of the dry (or wet) ingredients? Yes, unless we know that it can't."""
    name = _plain((line.get("food") or {}).get("name") or "")
    if not name:
        return True
    last = name.split()[-1]
    return not _FLOUR.search(name) and last not in _MEAT if kind == "wet" else last not in _NEVER_DRY or bool(_CAN_BE_DRY.search(_line_text(line)))


class _Groups:
    """"The dry ingredients", read from the first step to the last. When an earlier step put them together by name, and it is certain
    that these are all of them, the words are only about what is in already. If not, they can be every line that can be dry."""

    def __init__(self, names: list[tuple[set[str], set[str]]], ingredients: list[dict], words: list[set[str]]):
        self.ingredients = ingredients
        self.foods = [(_plain((i.get("food") or {}).get("name") or "").split() or ["?"]) for i in ingredients]
        own = [{w for w in food[-1:] if w not in _AROUND | _MIXTURE and re.fullmatch(r"[^\W\d_]{3,}", w) and _can_mean(w, words) <= {at}} for at, food in enumerate(self.foods)]
        self.each = [_find_names(full | short | last) for (full, short), last in zip(names, own)]  # "the coconut" is the desiccated coconut
        self.every = _find_names({n for (full, short), last in zip(names, own) for n in full | short | last})

    def _can_name(self, text: str) -> list[list[int]]:
        """For each name in a text the lines that have it."""
        return [[at for at, name in enumerate(self.each) if name and name.fullmatch(m.group(0))] for m in self.every.finditer(text)] if self.every else []

    def _named(self, text: str) -> list[int]:
        """The lines that a text names; -1 for a name that two of them have."""
        return [f[0] if len(f) == 1 else -1 for f in self._can_name(text)]

    def _hide(self, text: str) -> str:
        return _OTHER_AMOUNT.sub("§", _A_THING.sub("the ", self.every.sub("§", text) if self.every else text))

    def _of_kind(self, text: str, every_one: bool) -> dict[str, set[int]]:
        """"flour, sugar and salt" is dry, "milk, eggs and sugar" is wet: two or more, and one that can't be in the other group."""
        lines, out = set(self._named(text)), {}
        for kind, known, other in (("dry", _DRY, _WET), ("wet", _WET, _DRY)):
            those = {at for at in lines if at >= 0 and self.foods[at][-1] in known and _can_be(kind, self.ingredients[at])}
            if len(those) > 1 and any(self.foods[at][-1] not in other for at in those) and (those == lines or not every_one):
                out[kind] = those
        return out

    def _put_together(self, clause: str) -> dict[str, set[int]]:
        verbs = {v.group(1) for v in _VERB.finditer(clause)}
        return self._of_kind(clause, True) if verbs and verbs <= _TOGETHER and _harmless(it := self._hide(clause), _TOGETHER) and not _FROM_TO.search(it) else {}

    def _which(self, m: re.Match) -> str:
        those = m.group(1) or m.group(2)
        return those if not re.search(r"\bof\s*$", m.string[:m.start()]) and len(self._named(those)) > 1 and _ONLY_NAMES.fullmatch(self._hide(those)) else m.group(0)

    def _all_of(self, kind: str, those: set[int]) -> bool:
        """Are these all of them? Not when a flour is not in it, or when nothing says where the baking powder goes."""
        return len(those) > 1 and not any(at not in those and _can_be(kind, line) and (at not in self.somewhere or kind == "dry" and _FLOUR.search(" ".join(self.foods[at])))
                                          for at, line in enumerate(self.ingredients))

    def _points_back(self, kind: str, before: str, after: str) -> bool:
        if not self._all_of(kind, set().union(*self.made[kind])) or _NOT_THE_GROUP.match(after):
            return False
        before = re.sub(r"\b(?:all\s+)?(?:of\s+)?(the\s+|your\s+)?$", r"\1", self._hide(before))
        if m := _SOME_OF_THEM.search(before):
            self.some.add(kind)
        elif (m := _REST_OF_THEM.search(before)) and kind not in self.some:
            return False
        before = before[:m.start()] if m else before
        verbs = [v.group(1) for v in _VERB.finditer(before)]
        return _harmless(before, _USE | {"make", "a", "well"}) and bool(
            _INTO_IT.search(before) or verbs and (verbs[-1] in ("add", "pour", "tip", "fold", "spoon") or _TO_THE_REST.match(after)))  # not "whisk the dry ingredients"

    def _on_top(self, clause: str) -> set[str]:
        """For which groups this can be what is left of an ingredient. "Serve with syrup" is not for the wet ones, "brush with butter" is."""
        verbs = {v.group(1) for v in _VERB.finditer(clause)}
        return ({"dry"} if verbs & _ON_TOP or _ON_IT.search(self._hide(clause)) else set()) | ({"wet"} if verbs & {"brush", "grease"} else set())

    def read(self, texts: list[str]) -> tuple[list[str], set[int]]:
        """The steps with "mixture" for these words, and the lines that they can use without naming them."""
        steps = [_sentences(t) for t in texts]
        if not any(_GROUP.search(s) or _WET_INTO_DRY.search(s) or _DRY_MIX.search(s) for step in steps for s in step):
            return texts, set()
        self.made: dict[str, list[set[int]]] = {"dry": [], "wet": []}  # what was put together by name and is still in its bowl
        self.some: set[str] = set()  # "half the dry ingredients": the remaining ones are the other half
        self.somewhere = {at for step in steps for s in step for at in self._named(s)}
        said: dict[str, set[int]] = {"dry": set(), "wet": set()}  # everything that was put together by name
        meant: set[str] = set()  # the groups that the steps speak of
        on_top: dict[str, set[int]] = {"dry": set(), "wet": set()}
        last: set[int] = set()
        fresh: tuple[str, set[int]] | None = None  # just put together, and the next words can be about it: "rub in the butter"
        unsure: set[int] = set()
        out = []
        for text, step in zip(texts, steps):
            new = []
            for sentence in step:
                meant |= {"dry" if w == "dry" else "wet" for m in _GROUP.finditer(sentence) for w in m.groups() if w}
                sentence = _GROUP_LIST.sub(self._which, sentence)
                pair, before = _WET_INTO_DRY.search(sentence), {kind for kind in said if said[kind]}
                if pair and not {"wet", "dry"} <= set(re.findall(r"\w+", pair.group(0))):
                    pair = None  # "add half the dry ingredients, the milk and the remaining dry ingredients"
                start, done = 0, ""
                for a, b in [*(m.span() for m in _CLAUSE.finditer(sentence)), (len(sentence), len(sentence))]:
                    clause, tail = sentence[start:a], sentence[a:b]
                    plain = _no_spans(_TO_CREAM.sub(r"\1beat", clause))
                    groups = list(_GROUP.finditer(clause))
                    if fresh and (groups or _OWN_BOWL.search(plain)):
                        fresh = None
                    elif fresh and not _harmless(plain, _USE | _DONE | {"set"}):
                        self.made[fresh[0]].remove(fresh[1])
                        fresh = None
                    for kind, made in self.made.items():
                        there = set().union(*made)  # "the flour mixture" is the dry one, "the butter mixture" is not
                        if there and _USED_UP.search(self.every.sub(lambda m: "§" if there & set(self._named(m.group(0))) else "¤", plain) + tail):
                            made.clear()
                            fresh = None if fresh and fresh[0] == kind else fresh
                    together = self._put_together(plain)
                    for kind, those in together.items():
                        self.made[kind].append(those)
                        fresh = kind, those
                    here = {at for both in self._can_name(clause) for at in both}  # "the sugar" can be the brown sugar
                    if not here and _WITH_IT.match(plain):  # "sprinkle over": what was named just before
                        on_top["dry"] |= last
                    if tops := self._on_top(plain):
                        for kind in tops:
                            on_top[kind] |= here - set().union(*together.values())
                    else:
                        for kind, those in self._of_kind(clause, False).items():
                            said[kind] |= those
                    last = here or last
                    end = 0
                    for m in groups:
                        both = m.group(1) or pair and pair.start() < start + m.end() and start + m.start() < pair.end()
                        for kind in {"dry" if w == "dry" else "wet" for w in m.groups() if w} if not both else ():
                            if not (self._all_of(kind, said[kind]) and _UNTIL_THEY.search(clause[:m.start()]) and _ARE_IN.match(clause[m.end():]) or self._points_back(kind, _GROUP.sub("mixture", clause[:m.start()]), sentence[start + m.end():])):
                                unsure |= {at for at, line in enumerate(self.ingredients) if _can_be(kind, line)}
                        if both:  # "combine the wet and dry ingredients"
                            pair = pair or m
                        else:
                            done += clause[end:m.start()] + "mixture"
                            end = m.end()
                    done += clause[end:] + tail
                    start = b
                kinds = {"dry", "wet"} if pair else {"dry" if (m.group(1) or m.group(2)) == "dry" else "wet" for m in _ALSO_A_GROUP.finditer(done)}
                meant |= kinds
                for kind in kinds:  # "pour the wet into the dry": what was named before
                    if kind not in before or pair and _SEPARATELY.search(sentence):
                        unsure |= {at for at, line in enumerate(self.ingredients) if _can_be(kind, line)}
                if pair:
                    done = re.sub(r"\b(?:wet|dry|liquid)\s+(?:and|&|or)\s+(?:the\s+)?(?:wet|dry|liquid)\s+ingredients?\b", "mixture", done)
                new.append(done)
            out.append("\n".join(new) if new != step else text)
        return out, unsure | {at for kind in meant for at in on_top[kind] if _can_be(kind, self.ingredients[at])}


def find(original_steps: list[dict], ingredients: list[dict], new: list[dict], lines: list[str | None]) -> list[list[str]]:
    """The links to add, for each step in ``new`` (the AI's answer, after the checks): reference ids, in the order of
    the ingredient list. ``lines``: the reference ids in the order in which the AI saw the ingredients."""
    old_texts, texts = ([s.get("text") or "" for s in steps] for steps in (original_steps, new))
    given: dict[str, set[int]] = {}
    for n, s in enumerate(new):
        uses = s.get("uses")
        for k in uses if isinstance(uses, list) else []:
            if type(k) is int and 1 <= k <= len(lines) and lines[k - 1]:
                given.setdefault(lines[k - 1], set()).add(n)
    refs = [i.get("referenceId") for i in ingredients]
    linked = {r.get("referenceId") for s in original_steps for r in s.get("ingredientReferences") or []}
    names = [_names(i) for i in ingredients]
    out: list[list[str]] = [[] for _ in new]
    last = [{_stem(n.split()[-1]) for n in full} for full, _ in names]
    words = [_bare(_line_text(i)) | (set() if ends & _ON_A_LIST else {"?"}) for i, ends in zip(ingredients, last)]
    named = [_bare(" ".join(both[0])) or w for both, w in zip(names, words)]  # still text: all of it
    for at, (full, short) in enumerate(names):
        for word in {n.split()[-1] for n in full if " " in n and not re.search(r"\b(?:of|and|with|in)\b", n)} & _ALONE:
            if _can_mean(word, words) <= {at}:
                short.add(word)
    # a short name that two lines can have says nothing: "the beans"
    every = _find_names({n for at, both in enumerate(names) for n in both[0] | {
        s for s in both[1] if not _could_be_another(s, [(names[k], i) for k, i in enumerate(ingredients) if k != at], [])}})
    grouped: set[int] = set()
    if any(_GROUP_WORD.search(t) for t in old_texts + texts):
        groups = _Groups(names, ingredients, words)
        (old_texts, grouped), (texts, new_grouped) = groups.read(old_texts), groups.read(texts)
        grouped |= new_grouped
    old_plain, plain = ([_no_spans(_plain(t)) for t in part] for part in (old_texts, texts))
    unsure = grouped.union(*(_unsure(t, every, named, words, last) for t in old_texts + texts))  # "add the rest": of what?
    for part in (old_plain, plain) if every else ():  # "scatter over the noodles", and they are in already: what goes over them?
        for n, text in enumerate(part):
            for m in re.finditer(_OVER + _HOWS + f"({every.pattern})", text):
                if (m.group(1) or re.match(r"\s*(?:[.;]|$)", text[m.end():])) and _find_names({m.group(2)}).search(" . ".join([*part[:n], text[:m.start()]])):
                    return out
    for at, (line, ref) in enumerate(zip(ingredients, refs)):
        if at in unsure or ref not in given or ref in linked or refs.count(ref) != 1 or _in_parts(line):
            continue
        others = [(names[k], i) for k, i in enumerate(ingredients) if k != at]
        name = _find_names({n for n in names[at][0] | names[at][1]
                            if not _could_be_another(n, others, old_texts if n in names[at][0] else [])})
        if not name or _shares_the_end(names[at][0], others, plain + old_plain):
            continue
        longer = _find_names(names[at][0] | names[at][1] | {n for both, _ in others for n in both[0] | both[1]})
        theirs = _find_names({w for k, i in enumerate(ingredients) if k != at for w in _their_words(names[k][0]) if at not in _can_mean(w, words)})
        was, now = ([_said(t, name, longer, line, theirs, lambda rest: at in _unsure(rest, None, named, words, last)) for t in part] for part in (old_texts, texts))
        said = [n for n in sorted(given[ref]) if now[n]]  # not a step that only has "the butter mixture"
        if len(said) != 1:
            continue
        [step] = said
        sources = checks._sources(new[step], len(old_texts))
        # "Mix everything", and sugar on top later: was some of it in there?
        if any(_EVERYTHING.search(t) for t in plain[:step] + old_plain[:min(sources, default=0)]):
            continue
        if re.search(r"\b(?:salt|pepper|seasoning)\b", _line_text(line)) and any(
                _SEASON.search(t) for part, own in ((plain, [step]), (old_plain, sources)) for k, t in enumerate(part) if k not in own):
            continue
        here, there = now[step], set().union(*(was[k] for k in sources))
        elsewhere = set().union(*now[:step], *(x - {"later"} for x in now[step + 1:]),
                                *(x - {"later"} for k, x in enumerate(was) if k not in sources))
        if here == {"all"} and "all" in there and "no" not in here | there and not elsewhere:
            out[step].append(ref)
    return out


def own(steps: list[dict], ingredients: list[dict]) -> list[dict]:
    """The recipe's own steps, words unchanged, with the links that are certain (LINK_STEPS, no AI). Nobody proposes here, so each line is tried at each step and
    the words alone decide. A recipe with any link is left alone: someone may have made it."""
    if any(s.get("ingredientReferences") for s in steps):
        return steps
    refs = [i.get("referenceId") for i in ingredients]
    said = [{"text": s.get("text") or "", "from": [n], "uses": list(range(1, len(refs) + 1))} for n, s in enumerate(steps, 1)]
    return [{**copy.deepcopy(s), "ingredientReferences": [{"referenceId": ref} for ref in more]} if more else s
            for s, more in zip(steps, find(steps, ingredients, said, refs))]


def _shares_the_end(names: set[str], others: list[tuple[tuple[set[str], set[str]], dict]], texts: list[str]) -> bool:
    """"The onion and garlic powder", and there is a line of onion powder too."""
    ends = {full.removeprefix(n + " ") for (every, _), _ in others for full in every for n in names if full.startswith(n + " ")}
    return any(re.search(rf"\b{re.escape(n)}\s*(?:,|&|\band\b|\bor\b)[^.;]*\b{re.escape(end)}\b", t) for n in names for end in ends for t in texts)


def _could_be_another(name: str, others: list[tuple[tuple[set[str], set[str]], dict]], texts: list[str]) -> bool:
    for (full, short), line in others:
        if _same(name, full):
            return True
        ends_so = any(m.end() == len(n) for n in full for m in _find_names({name}).finditer(n))
        if (_same(name, short) or ends_so) and not any(_find_names(full).search(_plain(t)) for t in texts):
            return True  # "sugar", and the powdered sugar is not called that anywhere
        if not full and _find_names({name}).search(_line_text(line)):  # still text, or a name like "1% milk"
            return True
    return False


# --- a step that has its links already, cut into lines (the easy copies) ---------------------------------

_SOME_BEFORE = re.compile(rf"\b(?:an?\s+)?(?:{_SOME}|(?:the\s+)?other\s+half)\s+(?:of\s+)?(?:(?:the|your)\s+)?{_HOWS}$")  # "the rest of the butter"
_ALL_OF_THEM = re.compile(r"\bingredients\b|\beverything\b")
_NOT_ANOTHER = _PIECE | _words("juice zest yolk yolks white whites leaf leaves")  # "egg yolks" are of the eggs, "butter beans" not of the butter


def _written_names(line: dict) -> list[set[str]]:
    """The names of a line, the surest first. A line that is still text: "brown sugar" and then "sugar"."""
    full, short = _names(line)
    if full:
        return [full, short]
    text = _plain((line.get("food") or {}).get("name") or line.get("note") or line.get("originalText") or line.get("display") or "")
    words = [w for w in re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", re.split(r"[,(]", text)[0]) if w not in checks.MEASURE_UNITS and w not in checks.FILLER]
    return [{" ".join(words)} - {""}, {" ".join(words[n:]) for n in range(1, len(words))}]


def places(texts: list[str], ingredients: list[dict], linked: list[str]) -> dict[str, list[int]]:
    """Under which of these lines, made of one step, each ingredient of that step goes: where it is used first, and again where some of
    it is ("the rest of the butter"). None when no line surely says it: a wrong link is worse than none."""
    if len(texts) == 1:
        return {ref: [0] for ref in linked}
    refs = [i.get("referenceId") for i in ingredients]
    names = [_written_names(i) for i in ingredients]
    words = [_bare(_line_text(i)) for i in ingredients]
    for at, (full, short) in enumerate(names):  # "the oil" is the olive oil, and "the cheese" the cheddar, when no other line can be meant
        own = {w for n in full for w in n.split()[-1:] if len(w) > 2 and w not in _AROUND | _MIXTURE}
        names[at] += [{w for w in some if _can_mean(w, words) <= {at}} for some in (own, _their_words(full))]
    found = [[_find_names(some) for some in line] for line in names]
    every = _find_names({n for line in names for some in line for n in some})
    sure: dict[str, list[tuple[int, bool]]] = {ref: [] for ref in linked}
    maybe: dict[str, list[tuple[int, bool]]] = {ref: [] for ref in linked}
    group = None
    for n, text in enumerate(texts):
        for sentence in _sentences(text):
            if is_warning(sentence):
                continue  # "Do not let the butter brown."
            sentence = _TO_CREAM.sub(r"\1beat", sentence)
            if group is None and _ALL_OF_THEM.search(sentence):
                group = n
            forbidden = [x for said in nots.read(sentence)[0] for x in said.words]
            for m in every.finditer(sentence) if every else ():
                rank = {at: k for at, line in enumerate(found) for k, name in reversed(list(enumerate(line))) if name and name.fullmatch(m[0])}
                if nots.root(m[0].split()[-1]) in forbidden:
                    continue
                best = {refs[at] for at, k in rank.items() if k == min(rank.values())} & set(linked)
                before, after = re.search(r"([^\W\d_]+)\s+$", sentence[:m.start()]), re.match(r"\s+([^\W\d_]+)", sentence[m.end():])
                another = any(x and _stem(x[1]) in _ON_A_LIST and x[1] not in _USE | _HOW for x in (before, after if after and after[1] not in _NOT_ANOTHER else None))
                part = bool(_SOME_BEFORE.search(sentence[:m.start()]) or (a := _OWN_AMOUNT.search(sentence[:m.start()])) and a[1] not in ("a", "an"))
                for ref in best or {refs[at] for at, k in rank.items() if k < 2} & set(linked):
                    (sure if best and min(rank.values()) < 3 and not another else maybe)[ref].append((n, part))
            if _SEASON.search(sentence):
                for at, ref in enumerate(refs):
                    if ref in maybe and re.search(r"\b(?:salt|pepper|seasoning)\b", _line_text(ingredients[at])):
                        maybe[ref].append((n, False))
    out = {}
    for ref in linked:
        here = sure[ref] or maybe[ref] or ([(group, False)] if group is not None else [])
        out[ref] = sorted({here[0][0], *(n for n, part in here[1:] if part)}) if here else []
    return out
