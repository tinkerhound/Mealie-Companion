"""Plain words for the settings pages.

The files, Docker and the commands keep the short values (``nlp``, ``wait-then-continue``). On the web page
each choice gets a name and one line that says what it does, so nobody has to know those values.
"""

from __future__ import annotations

from typing import Any

from .options import _EVENT_KEYS, _EVENT_TEXT

# key -> value -> (name on the button, what it does)
CHOICES: dict[str, dict[str, tuple[str, str]]] = {
    "DRY_RUN_PARTS": {
        "ingredients": ("Ingredients", "Amounts, units, foods and new foods. The other measurements of a recipe wait until its ingredients are done."),
        "measurements": ("Other measurements and step times", "Also linking ingredients to the steps as they are. They wait. Nothing shows them until this is off."),
        "steps": ("Clearer steps and step names", ""),
        "titles": ("Titles", ""),
        "tags": ("Tags", "Also tidying old tags and deleting unused ones."),
        "easy": ("Easy copies", "Also handing on a change between a recipe and its copy."),
        "author": ("From the recipe's page", "The author, and what else that page adds."),
    },
    "MEALIE_LINK_USE": {
        "public": ("Public address", "Works at home and away."),
        "home": ("Home address", "Only works at home."),
        "auto": ("Automatic", "The home address while you are at home, otherwise the public one.")},
    "MEALIE_BACKUP": {
        "off": ("Off", "Companion makes no backups of Mealie."),
        "daily": ("Every day", "At the time below."),
        "weekly": ("Every week", "Seven days after the last one, at the time below.")},
    "PARSER": {
        "nlp": ("Standard", "Mealie's normal parser (nlp). Best for most people."),
        "brute": ("Simple", "Mealie's basic parser (brute). Understands less."),
        "openai": ("Mealie's AI", "Only works if you set up AI in Mealie itself.")},
    "RANGES": {
        "text": ("Leave as written", "The line stays as text."),
        "low": ("Lowest", "“4-5 cups” becomes 4 cups."),
        "middle": ("Middle, rounded", "The middle, rounded to an amount you can measure."),
        "middle-exact": ("Exact middle", "“4-5 cups” becomes 4 1/2 cups."),
        "high": ("Highest", "“4-5 cups” becomes 5 cups.")},
    "FOOD_NAMES": {
        "lower": ("Small letters, names with a capital", "olive oil, Greek yogurt, Dijon mustard. As most cookbooks do it."),
        "all_lower": ("Everything small", "olive oil, greek yogurt."),
        "title": ("Every word with a capital", "Olive Oil, Greek Yogurt, Cream of Tartar."),
        "sentence": ("First word with a capital", "Olive oil, Greek yogurt."),
        "upper": ("All capitals", "OLIVE OIL, GREEK YOGURT."),
        "as_written": ("As the recipe has it", "Olive Oil in one recipe, olive oil in the next: the first one counts.")},
    "MEASURE_LINES": {
        "off": ("Nothing", "The lines stay as they are."),
        "amount": ("The amount", "(905 g) under 2 pounds beef. Mealie does not recalculate it: with other servings it is wrong. It "
                                 "also goes along to your shopping list."),
        "rule": ("The rule", "(1 lb = 454 g) under 2 pounds beef. Always right, but you do the last bit of math.")},
    "MEASURE_ADD": {
        "both": ("The other one", "Whichever the recipe uses, the other one is added."),
        "metric": ("Only metric", "Adds °C, grams, millilitres and cm."),
        "us": ("Only US", "Adds °F, ounces, pounds, cups and inches.")},
    "CLEANUP_LEVEL": {
        "light": ("Only the wording", "Every step stays where it is."),
        "normal": ("Wording and order", "Steps may also move, be joined or be split where that clearly helps."),
        "thorough": ("Rewrite freely", "Splits long steps and joins short ones wherever it reads better.")},
    "STEP_NAMES": {
        "off": ("Off", "Steps keep the names they have."),
        "missing": ("Only missing names", "Steps without a name, or with one like Step 1."),
        "all": ("All steps", "Also suggests a new name for steps that have one.")},
    "EASY_FOR": {
        "chosen": ("Only the ones I pick", "You ask for them on the page Easy to follow."),
        "new": ("Also every new recipe", "Each one still waits for your OK.")},
    "EASY_STYLE": {
        "standard": ("Single actions", "One thing to do in every step."),
        "adhd": ("ADHD Friendly", "As few words as possible. Small things that belong together are one step.")},
    "EASY_SYNC": {
        "ask": ("Ask me first", "The same change for the other one waits for your OK. Each change on its own."),
        "off": ("Do nothing", "The two go their own ways."),
        "auto": ("Without asking", "Changes recipes nobody looked at, the original too. Only with a Mealie backup from the last 24 hours.")},
    "EASY_SYNC_WHERE": {
        "to-copy": ("Only the copy", "A change to the original goes to the copy by itself."),
        "to-original": ("Only the original", "A change to the copy goes to the original by itself."),
        "both": ("Both", "Both ways by itself. Your original recipe is changed too.")},
    "TITLE_REMOVE_WHERE": {
        "ends": ("Start and end", "Only words the name begins or ends with."),
        "anywhere": ("Anywhere", "Also words in the middle of the name.")},
    "TITLE_APPLY": {
        "ask": ("Ask me first", "The new name waits for your OK."),
        "auto": ("Without asking", "New recipes get the new name by themselves. Undo works.")},
    "TAG_CLEANUP": {
        "off": ("Off", "Tags already in Mealie are left alone."),
        "recipes": ("Tidy recipes only", "Takes junk and double tags off recipes. Never deletes a tag."),
        "approve": ("Ask before deleting", "Also asks you if tags that nothing uses may go."),
        "auto": ("Do it all", "Also deletes tags that nothing uses, without asking.")},
    "AI_UNAVAILABLE": {
        "wait-then-continue": ("Wait a while", "Recipes wait for the AI for some hours, then go on without it."),
        "wait": ("Wait until it is back", "However long that takes."),
        "continue": ("Don't wait", "Recipes go on without the AI.")},
    "NOTIFY_LEVEL": {
        "problems": ("Only problems", "When something is broken."),
        "warnings": ("Problems and warnings", "Also when something needs attention soon."),
        "review": ("Also when I'm needed", "Also when something waits for your OK."),
        "activity": ("Everything", "Also every recipe Companion worked on.")},
    "CREATE_FOODS": {
        "off": ("Never", "The name stays in the note of the line."),
        "list": ("Only foods on the food list", "More than a thousand common foods, and the ones you add yourself."),
        "any": ("Every food", "Whatever name the recipe has, unless it looks like a piece of a line.")},
    "NOTIFY_GROUPING": {
        "per-check": ("Together", "One message for all recipes of one check."),
        "per-recipe": ("One for each recipe", "")},
    "APPROVE_ALL": {
        "off": ("Never", "Always one by one."),
        "unused-tags": ("Only unused tags", "One button to delete all tags that nothing uses."),
        "everything": ("Everything", "Also one button for all steps, all tags or all new names.")},
    "LOG_LEVEL": {
        "DEBUG": ("Everything", ""), "INFO": ("Normal", ""), "WARNING": ("Warnings", ""), "ERROR": ("Only errors", "")},
    # tags.yml
    "new_names": {
        "approve": ("Ask me first", "The AI suggests a new tag and waits for your OK."),
        "auto": ("Make it", "New tags are made without asking, up to a number per day."),
        "never": ("Never", "The AI only uses tags from your list.")},
    "write": {
        "direct": ("Add them right away", "You can undo it in History."),
        "suggest": ("Ask me first", "They wait for your OK on the Waiting page."),
        "follow-cleanup": ("Same as the steps", "Right away while “Suggest clearer steps” is on, otherwise they wait for your OK.")},
    "existing_recipes": {
        "command": ("Only when I start it", "With the command “tags tidy”, which shows everything first."),
        "auto": ("Little by little", "Companion does a few at each check."),
        "never": ("Never", "Older recipes stay as they are.")},
}
_SWITCH = {"auto": ("Automatic", ""), "on": ("Always", ""), "off": ("Never", "")}

# Help that differs from the text for Docker and the files: there it has to explain the values.
HELP = {
    "MEALIE_LINK_USE": "Where the Mealie button and the recipe links take you.",
    "MEALIE_BACKUP": "Companion's Mealie user must be a Mealie admin. The dry run does not stop backups: they change no recipe.",
    "MEALIE_BACKUP_TIME": "24-hour time, for example 03:30.",
    "PARSER": "What reads the ingredient lines.",
    "RANGES": "The range itself is kept in the note.",
    "BACKFILL": "Also work on recipes that were in Mealie before Companion, by itself and all of them. To do them 10 at a time when "
                "you ask: the page Older recipes, linked on Home.",
    "MIN_CONFIDENCE": "From 0 to 1. A line Mealie is less sure about than this stays as text, and the recipe gets the review tag.",
    "REVIEW_TAG": "Put on recipes with a line you should look at. Make this tag in Mealie first, unless Companion's user "
                  "may manage group data. Empty = no tag.",
    "DONE_TAG": "The name of a tag, for example Parsed by Companion. Each recipe whose ingredients Companion does from now on gets it, "
                "so that you can find them in Mealie. Make this tag in Mealie first, unless Companion's user may manage group data. "
                "Empty = no tag.",
    "CREATE_FOODS": "Add a food to Mealie when a recipe needs one that Mealie does not have. Companion's Mealie user needs "
                    "the right “manage group data”.",
    "FOOD_NAMES": "For the foods that Companion adds to Mealie. A food that is in Mealie already keeps its name: rename those on the page Names of foods (link on Home). Small letters are for English: "
                  "for German, where every noun has a capital, choose “First word with a capital” or “As the recipe has it”.",
    "MY_FOOD_NAMES": "Brands and other names in foods that Companion does not know, with commas, for example: Fage, Club House. They are always written just as you type them, "
                     "in each of the ways above except “As the recipe has it”. Also useful in another language. Only whole words count.",
    "RENAME_FOODS": "Every food in Mealie then follows the choice above, also one that you add in Mealie yourself. Only capitals change. The names from "
                    "before are saved first, and the page Names of foods puts them back. Before more than 20 at once, Companion makes a backup of Mealie. "
                    "Off = only on that page, where you say yes first.",
    "NEW_FOODS_PER_RECIPE": "Only while Companion creates missing foods. Lines above the limit stay as text, and the recipe gets the review tag. "
                            "0 = no limit.",
    "NEW_FOODS_PER_DAY": "The same for all recipes together. With a Mealie that has no foods yet and many recipes to do, you may want "
                         "more. 0 = no limit.",
    "AI_FOODS": "For a line such as “dry lavender buds”: the AI may pick a food that Mealie has already (lavender), and the other words go in the "
                "note. It never makes a food. If the AI is not sure or does not answer, the line is done without it. About a word that nobody knows, the AI may "
                "suggest on the page Waiting what was meant. Needs the AI (Settings, AI).",
    "SPLIT_TWO_FOODS": "“Salt and pepper to taste” becomes a line for salt and a line for pepper, both linked, each with “to taste”. Only without an "
                       "amount, and only when Mealie has both foods. Undo makes it one line again. Off = such a line stays as text.",
    "CLEANUP_LEVEL": "",
    "TITLE_REMOVE_WORDS": "With commas, for example: Recipe, Easy, The Best. Empty = names stay. Mealie makes a new web "
                          "address from a new name, so old links and bookmarks to that recipe stop working.",
    "TITLE_REMOVE_WHERE": "",
    "TITLE_TIDY": "GRANDMA'S BEST BBQ RIBS!!! becomes Grandma's Best BBQ Ribs! Also doubled spaces, codes like &amp; and loose dashes. "
                  "Other names stay as they are.",
    "EASY_SYNC": "Counts: ingredients, the order of the steps, times and temperatures. Not wording. Without asking is a "
                 "risk: Companion then changes recipes nobody looked at, the original too. It needs a Mealie backup from the last 24 hours "
                 "that it made itself, and turning this on switches on a daily backup.",
    "EASY_FOR": "Which recipes get an easy version. You approve each one.",
    "EASY_STYLE": "How short each step of the copy is.",
    "EASY_SYNC_WHERE": "Only for “Without asking”. With “Both”, an edit in the easy copy also changes your original recipe. What it may not change still asks.",
    "TITLE_APPLY": "Mealie makes a new web address from a new name, so old links and bookmarks to that recipe stop working.",
    "STEP_NAMES": "A short name for a step, like Bake. The step text stays as it is.",
    "MEASURE_STEPS": "350°F (175°C), 9x13-inch (23x33 cm), 1 cup (240 ml). While a suggestion for clearer steps waits for your "
                     "OK, this waits too.",
    "MEASURE_LINES": "In brackets, small under each ingredient: that is where Mealie shows an ingredient's note. Only where Mealie "
                     "can't convert the ingredient itself, so most lines get nothing. To change that: Advanced options.",
    "MEASURE_LINES_ALWAYS": "Mealie has its own unit switch. It works for units with a standard value, such as cups, grams and pounds, but "
                            "it leaves the bracket as it is: the line can then say the same size twice. Off = ingredients that Mealie can "
                            "convert get no bracket. On = they get one too. The steps and the note under the recipe always get them.",
    "MEASURE_NOTE": "All ingredients like “2 pounds (905 g) beef”, for the servings the recipe has now.",
    "MEASURE_OTHER": "Metric to US and US to metric: 2 pounds (905 g), 500 g (1.1 lb), 350°F (175°C).",
    "MEASURE_ADD": "Only for “The other system”.",
    "MEASURE_SMALLER": "In its own system, metric or US: 1.4 kg (1400 g), 1.5 l (1500 ml), 2 lb (32 oz), 1 quart (4 cups).",
    "MEASURE_BIGGER": "In its own system, metric or US: 1500 g (1.5 kg), 2000 ml (2 l), 32 oz (2 lb), 4 cups (1 quart). Only "
                      "where people say it like that, so not for 200 g.",
    "MEASURE_GRAMS": "2 cups flour (480 ml / about 250 g). Only in the ingredient lines (“The amount”) and the note, so one of those has to be on. From a "
                     "fixed table of common baking foods, not the AI. Other foods get nothing. Not when only US is added.",
    "BAKERS_PERCENT": "A note for bread dough: Flour 100%, water 65%, salt 2%, yeast 1%. Only when the flour and the water or milk have a certain weight. "
                      "This works without the rest of this page.",
    "MEASURE_WEIGHTS": "Grams, kilograms, ounces and pounds.",
    "MEASURE_VOLUMES": "Millilitres, litres, cups, pints and quarts.",
    "MEASURE_TEMPERATURES": "°C and °F. They only have “The other system”.",
    "MEASURE_LENGTHS": "Centimetres and inches. They only have “The other system”.",
    "TAG_CLEANUP": "Starts after you checked the list on the page Tidy old tags.",
    "AI_BASE_URL": "Of your own AI server, such as Ollama: http://192.168.1.20:11434/v1. An online service that works "
                   "like OpenAI is fine too. Empty = no AI.",
    "AI_UNAVAILABLE": "Ingredients are always done, with or without the AI.",
    "AI_WAIT_HOURS": "Only with “Wait a while”.",
    "AI_ALERT_MINUTES": "How long a recipe has waited for the AI before you get the message that it is not answering. You get one message, and one when "
                        "it is back. Make it shorter than “Wait for the AI”.",
    "AI_TIMEOUT_SECONDS": "How long one answer may take. The first one after a pause is slower.",
    "AI_DURING_DRY_RUN": "Also make AI suggestions while the dry run is on. They change nothing in Mealie.",
    "AI_HELPER_URL": "For a program of your own that starts and stops the AI, such as a webhook in Home Assistant or a small script. Companion calls this "
                     "address when it needs the AI, and when it is done. No names of recipes are sent. How to make one: docs/API.md. Empty = off.",
    "AI_HELPER_KEY": "Only if your helper asks for one.",
    "AI_HELPER_DONE_MINUTES": "So long nothing waited for the AI and nothing was asked. Then your helper may stop it.",
    "NOTIFY_LEVEL": "",
    "NOTIFY_SUMMARY_TIME": "24-hour time, for example 08:00.",
    "max_tags": "The most tags the AI adds. Tags already on the recipe don't count.",
    "NOTIFY_GROUPING": "",
    "APPROVE_ALL": "Buttons on the Waiting page to approve many things at once. You are always asked if you are sure.",
    "DRY_RUN": "On = Companion only shows what it would do. Nothing in Mealie changes, except when you press Undo or do "
               "one recipe for real.",
    "DRY_RUN_PARTS": "While the dry run is off, what you tick here still only shows what it would do. Approve on the Waiting page then changes nothing "
                     "either for that part. Ingredients: Companion lists them on the Dry run page. Undo always works.",
    "LEAVE_ALONE_TAG": "The name of a tag, for example Hands off. Companion never touches a recipe that has it.",
    "ARCHIVE_TAG": "The name of a tag for old or failed recipes, for example Archive. The page of one recipe, opened with the button Send to Companion in "
                   "Mealie, then has a button to archive it. Companion leaves archived recipes alone and out of its lists of things to do. Mealie's own list "
                   "of all recipes and its search still show them: to keep them out of a cookbook, give the cookbook in Mealie a filter that leaves out this "
                   "tag. Another name here, or none, changes nothing in Mealie: the old tag stays on its recipes.",
    "ONLY_TAG": "The name of a tag. While it is set, Companion by itself only works on recipes that have it: handy to try it on a few. "
                "The others wait. An easy copy goes by the tags of its original. Older recipes still need a press on their page. "
                "Empty = all recipes.",
    "ONLY_USERS": "Tick people, and Companion by itself only works on recipes they added to Mealie. The others wait. With “Only recipes with "
                  "this tag” too, a recipe needs both. An easy copy goes by its original. Nobody ticked = everyone's recipes.",
    "KEEP_AUTHOR": "Mealie visits the web page of each new recipe once more, and Companion keeps the name, links and email address the "
                   "author published there. You see them on the page “From the recipe's page”, not in Mealie. "
                   "Companion itself never visits the site for this, so now and then a name is missing that you can still look up there.",
    "UNDO_DAYS": "After that a change can't be undone any more, but it stays in the history. 0 = forever.",
    "REMEMBER_DAYS": "For people who tick “Remember me” when they sign in. 0 = switched off, and everyone it remembers has to "
                     "sign in again.",
    "UPDATE_CHECK": "Asks GitHub twice a day and shows it here. Nothing about you or your recipes is sent, and you always "
                    "update Companion yourself.",
    "POLL_SECONDS": "How often Companion looks for new recipes.",
    "SETTLE_SECONDS": "So that you can finish typing: Companion waits until nobody edited the recipe for this long.",
    "STALE_SECONDS": "When Mealie can't be reached for this long, Companion reports a problem.",
    "new_names": "When no tag on your list fits.",
    "write": "",
    "existing_recipes": "New recipes are tidied by themselves.",
    "new_names_per_day": "Only with “Make it”.",
}
# "Automatic" is explained once, above these switches.
HELP.update({key: _EVENT_TEXT[event][1] for key, event in _EVENT_KEYS.items()})
_MINUTES = ("quick_minutes", "quick_prep_minutes", "easy_minutes", "weeknight_minutes")


def plain(key: str, choices: tuple[str, ...], unit: str = "") -> dict[str, Any]:
    """What a field needs besides its value: names for the choices, and what each one does."""
    known = CHOICES.get(key) or (_SWITCH if choices == ("auto", "on", "off") else {})
    return {"words": {c: known[c][0] if c in known else c for c in choices},
            "why": {c: known[c][1] for c in choices if c in known and known[c][1]},
            "unit": "minutes" if key in _MINUTES else unit}


def shown(key: str, value: str) -> str:
    """A value as the pages name it, for History."""
    if key == "ONLY_USERS":
        return f"{n} {'person' if n == 1 else 'people'}" if (n := len(value.split(", ")) if value else 0) else "everyone"
    known = CHOICES.get(key) or (_SWITCH if key.startswith("NOTIFY_") else {})
    if key == "DRY_RUN_PARTS":
        return ", ".join(known[p][0] for p in value.split(", ") if p in known) or "none"
    return known[value][0] if value in known else value
