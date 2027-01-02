"""Every Companion setting in one list: default, check, label, help and group.

``OPTIONS`` is the one source for the defaults in ``Config``, the checks in ``load_config``,
the text of ``settings.yml`` and, later, the form on the web page, so they can't disagree.
The options for AI tags are separate: see ``tagsettings.py`` and ``tags.yml``.

Values arrive as text, from Docker or from ``settings.yml``, and go through the same ``check``.
Error messages never contain the value of a secret.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from .ai_extra import clean as clean_extra
from .food_case import check_own
from .lines import RANGE_MODES
from .measures import DIRECTIONS
from .store import whole

PARSERS = ("nlp", "brute", "openai")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
AI_UNAVAILABLE_MODES = ("wait-then-continue", "wait", "continue")
NOTIFY_LEVELS = ("problems", "warnings", "review", "activity")  # each includes the ones before
# Per-event switches (auto = follows NOTIFY_LEVEL) and the level each event belongs to.
NOTIFY_EVENTS = {
    "version": "warnings",  # untested Mealie version
    "skipped": "warnings",  # recipe skipped after repeated failures
    "ai": "warnings",  # recipes wait for the AI / AI is back
    "signin": "warnings",  # too many wrong passwords on the web page
    "review": "review",  # recipe tagged for review
    "suggestion": "review",  # clean-up suggestion waiting for approval
    "tags": "review",  # new tag names or unused tags waiting for approval; unused tags deleted
    "processed": "activity",  # recipe parsed
    "foods": "activity",  # new foods created
}
NOTIFY_SWITCHES = ("auto", "on", "off")
# TAG_CLEANUP: off | recipes (fix tags on each recipe, never delete from Mealie) |
# approve (same, plus empty tags wait for the owner's OK to delete) | auto (deletes them itself)
TAG_CLEANUP_MODES = ("off", "recipes", "approve", "auto")
# CLEANUP_LEVEL: how much a suggestion for clearer steps may change. The same checks for all three.
CLEANUP_LEVELS = ("light", "normal", "thorough")
# FOOD_NAMES: how the names of foods are written (``food_case.py``)
FOOD_STYLES = ("lower", "all_lower", "title", "sentence", "upper", "as_written")
# CREATE_FOODS: which foods Companion makes in Mealie. Before the food list it was on or off: true is any, false is off
CREATE_FOODS_MODES = ("off", "list", "any")
STEP_NAMES_MODES = ("off", "missing", "all")
# EASY_FOR and EASY_STYLE: which recipes get an Easy to follow version, and how short its steps are
EASY_FOR_MODES = ("chosen", "new")
EASY_STYLES = ("standard", "adhd")
# EASY_SYNC: what happens when the original or its copy is edited; EASY_SYNC_WHERE: where auto may write by itself
EASY_SYNC_MODES = ("ask", "off", "auto")
EASY_SYNC_WHERE_MODES = ("to-copy", "to-original", "both")
TITLE_WHERE_MODES = ("ends", "anywhere")
TITLE_APPLY_MODES = ("ask", "auto")
TITLE_PHRASES_MAX, TITLE_PHRASE_CHARS = 50, 60
MY_FOOD_NAMES_MAX = 200
# MEASURE_LINES: what goes behind an ingredient line: nothing | what it comes to ("905 g") | the rule ("1 lb = 454 g")
MEASURE_LINES_MODES = ("off", "amount", "rule")
NOTIFY_GROUPINGS = ("per-check", "per-recipe")
# Which Mealie address links open; auto = by where the visitor is.
LINK_MODES = ("public", "home", "auto")
# APPROVE_ALL: which kinds on the Waiting page have a button for all of them at once.
APPROVE_ALL_MODES = ("off", "unused-tags", "everything")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

# DRY_RUN_PARTS: what can stay in a dry run on its own, and the features (as in the snapshots) that belong to it.
DRY_PARTS = {"ingredients": ("parse", "words"), "measurements": ("measure",), "steps": ("cleanup", "names"), "titles": ("titles",), "tags": ("tags", "tidy"),
             "easy": ("easy", "easy-sync"), "author": ("author",)}

BACKUP_MODES = ("off", "daily", "weekly")

# Groups, in the order they are shown.
MEALIE, PARSING, CLEANUP, EASY, MEASURES, TAGS, AI, NOTIFICATIONS, WEB, ADVANCED = GROUPS = (
    "Mealie", "Parsing", "Clean-up", "Easy to follow", "Measurements", "Tags", "AI", "Notifications", "Web page", "Running")


# Only Mealie's admins may see and change these on the web page: who gets in, where messages go, and what
# lets the AI change recipes without anyone's OK.
ADMIN_GROUPS = (NOTIFICATIONS, WEB)
ADMIN_KEYS = ("MEALIE_URL", "MEALIE_TOKEN", "CLEANUP_AUTO", "TITLE_APPLY", "APPROVE_ALL", "EASY_SYNC", "EASY_SYNC_WHERE",
              "AI_HELPER_URL", "AI_HELPER_KEY", "AI_HELPER_DONE_MINUTES", "MEALIE_BACKUP", "MEALIE_BACKUP_TIME", "MEALIE_BACKUP_KEEP", "MEALIE_BACKUP_CHECK")


class ConfigError(Exception):
    """One or more settings are missing or invalid."""

    def __init__(self, problems: list[str], where: str = ""):
        self.problems = problems
        super().__init__(f"Invalid settings{' in ' + where if where else ''}:\n"
                         + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class Option:
    key: str  # the name in settings.yml, in Docker and in every message
    group: str
    kind: str  # int, float, bool, choice, text, url, time, proxies, servers, users, parts
    default: Any
    label: str
    help: str
    choices: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    unit: str = "seconds"  # for int
    secret: bool = False  # kept in secrets.yml, never shown
    empty_is_off: bool = False  # set to nothing = off (otherwise nothing = the default)
    ai: str = ""  # what the pages say about the AI: only, better, none (needed), or "" = no label (filled in below)
    adds: str = ""  # with better: what the AI adds, and whose AI

    @property
    def field(self) -> str:
        """The name in ``Config`` (the NOTIFY_<event> switches share one field)."""
        return {"MEALIE_TOKEN": "token"}.get(self.key, self.key.lower())

    @property
    def event(self) -> str | None:
        """The event of a NOTIFY_<event> switch, else None."""
        return _EVENT_KEYS.get(self.key)


_EVENT_KEYS = {f"NOTIFY_{e.upper()}": e for e in NOTIFY_EVENTS}
_EVENT_TEXT = {
    "version": ("Untested Mealie version", "Mealie was updated to a version Companion was not tested with."),
    "skipped": ("Recipe skipped", "A recipe was skipped after repeated failures."),
    "ai": ("AI not answering", "Recipes wait for the AI, and when it is back."),
    "signin": ("Too many wrong passwords", "Someone tried too many wrong passwords on Companion's web page."),
    "review": ("Recipe needs a look", "A recipe got the review tag."),
    "suggestion": ("Step suggestion waiting", "Clearer steps for a recipe wait for your OK."),
    "tags": ("Tags waiting", "New tag names or unused tags wait for your OK, or unused tags were deleted."),
    "processed": ("Recipe parsed", "Every recipe Companion parsed."),
    "foods": ("New foods", "Companion created new foods in Mealie."),
}

OPTIONS: tuple[Option, ...] = (
    Option("MEALIE_URL", MEALIE, "url", "", "Mealie address",
           "Where Companion reaches Mealie, without /api at the end. Example: http://192.168.1.10:9925. Give Mealie a "
           "static local IP, or use a name that always points to it."),
    Option("MEALIE_TOKEN", MEALIE, "text", "", "Mealie token",
           "API token of the Mealie user Companion works as.", secret=True),
    Option("MEALIE_LINK", MEALIE, "url", "", "Public address of Mealie",
           "The address that also works away from home, for example https://recipes.example.com. Empty = links "
           "open the home address."),
    Option("MEALIE_LINK_USE", MEALIE, "choice", "public", "Links to Mealie open",
           "For the Mealie button and the recipe links: public = the public address; home = the home address; "
           "auto = the home address while you are on your home network, otherwise the public one.",
           choices=LINK_MODES),
    Option("MEALIE_LINK_HOME", MEALIE, "url", "", "Home address of Mealie",
           "Only if your browser needs another address at home than Companion does. Empty = the Mealie address."),
    Option("MEALIE_BACKUP", MEALIE, "choice", "off", "Back up Mealie",
           "Ask Mealie to make a full backup: off, daily or weekly. Companion's Mealie user must be an admin. The dry run "
           "does not stop backups: they change no recipe.", choices=BACKUP_MODES),
    Option("MEALIE_BACKUP_TIME", MEALIE, "time", "03:30", "Time of the backup",
           "24-hour time, in the container's time zone (TZ)."),
    Option("MEALIE_BACKUP_KEEP", MEALIE, "int", 7, "Backups to keep",
           "Of the scheduled backups, this many stay; older ones are deleted. Ones made by hand or another way are never "
           "deleted. 0 = keep them all.", minimum=0, maximum=1000, unit="backups"),
    Option("MEALIE_BACKUP_CHECK", MEALIE, "bool", True, "Check each new backup",
           "After Companion made a backup, it fetches the whole file from Mealie, looks whether it opens and has the recipes in "
           "it, and deletes its copy. That needs free space in Companion's data folder for one backup."),

    Option("PARSER", PARSING, "choice", "nlp", "Ingredient parser",
           "The parser Mealie uses: nlp, brute, or openai (Mealie's own AI parser).", choices=PARSERS),
    Option("RANGES", PARSING, "choice", "text", "Amounts like 4-5 cups",
           "text = leave the line as written; low, middle, middle-exact, high = use that amount and keep the "
           "range in the note. middle rounds to kitchen steps.", choices=RANGE_MODES),
    Option("MIN_CONFIDENCE", PARSING, "float", 0.85, "Lowest confidence",
           "Ingredients the parser is less sure about than this (0 to 1) get the recipe the review tag."),
    Option("REVIEW_TAG", PARSING, "text", "Needs review", "Review tag",
           "Put on recipes that need a look. Make the tag in Mealie first, unless Companion's user may manage group data: then Companion makes it. Empty = no tag.", empty_is_off=True),
    Option("DONE_TAG", PARSING, "text", "", "Done tag",
           "The name of a tag, for example Parsed by Companion. Put on each recipe whose ingredients Companion has done from now on, "
           "to find them in Mealie. Empty = no tag.", empty_is_off=True),
    Option("CREATE_FOODS", PARSING, "choice", "list", "Create missing foods",
           "Add foods Mealie does not know yet, when a recipe needs one: off = never; list = only foods on Companion's food list or your own; any = every "
           "food. The Mealie user needs the right to manage group data. An installation from before the food list that never set it keeps off.", choices=CREATE_FOODS_MODES),
    Option("FOOD_NAMES", PARSING, "choice", "lower", "How food names are written",
           "For the foods that Companion makes. lower = olive oil, and names keep their capital (Greek yogurt); all_lower = everything small (greek yogurt); "
           "title = Olive Oil; sentence = Olive oil; upper = OLIVE OIL; as_written = as the recipe has it. "
           "Lower is for English. For German, where every noun has a capital, choose sentence or as_written.", choices=FOOD_STYLES),
    Option("MY_FOOD_NAMES", PARSING, "text", "", "My own names",
           "Names in foods that Companion does not know, with commas between them, for example: Fage, Club House. They are always written just like that, "
           "whatever the style (not with as_written). Only capitals change."),
    Option("RENAME_FOODS", PARSING, "bool", False, "Rename foods by itself",
           "Rename all foods in Mealie that are not written like that, those there now and those that come later. Only capitals change. Off = only on the page "
           "Names of foods, where you say yes first."),
    Option("NEW_FOODS_PER_RECIPE", PARSING, "int", 20, "New foods in one recipe, at most",
           "With Create missing foods. The lines above this limit stay as text and the recipe gets the review tag. 0 = no limit.",
           minimum=0, maximum=1000, unit="foods"),
    Option("NEW_FOODS_PER_DAY", PARSING, "int", 100, "New foods in 24 hours, at most",
           "With Create missing foods. The lines above this limit stay as text and the recipe gets the review tag. 0 = no limit.",
           minimum=0, maximum=10000, unit="foods"),
    Option("AI_FOODS", PARSING, "bool", False, "Let the AI find the food",
           "For a food name that Mealie does not have like that, such as dry lavender buds: the AI may pick a food that is in Mealie already "
           "(lavender), and the other words go in the note. It never makes a food. Needs the AI; without it this does nothing."),
    Option("SPLIT_TWO_FOODS", PARSING, "bool", True, "Two foods in one line become two lines",
           "Salt and pepper to taste becomes a line for salt and a line for pepper. Only without an amount, and only when Mealie has both foods (black pepper counts as pepper). "
           "Off = such a line stays as text."),
    Option("BACKFILL", PARSING, "bool", False, "Include older recipes",
           "Also work on recipes that were in Mealie before Companion."),

    Option("CLEANUP", CLEANUP, "bool", False, "Suggest clearer steps",
           "Ask the AI for clearer steps for each new recipe. You approve each one, unless that is switched off below. Needs the AI."),
    Option("CLEANUP_LEVEL", CLEANUP, "choice", "normal", "How much may change",
           "light = only the wording, step by step; normal = also the order, and steps may be joined or split where that "
           "clearly helps; thorough = split long steps and join short ones wherever it reads better.",
           choices=CLEANUP_LEVELS),
    Option("CLEANUP_LINKS", CLEANUP, "bool", True, "Link ingredients to the steps",
           "Together with clearer steps, link each ingredient to the step where it goes in. Mealie shows it under that step, and its "
           "amount changes with the servings. Only where it is certain; links that are there stay. The Waiting page shows them under the new steps."),
    Option("CLEANUP_KEEP_CLEAR", CLEANUP, "bool", True, "Leave clear steps alone",
           "A step that is short and clear already keeps its own words, and a choice such as milk, cream or yogurt stays word for word. "
           "Off = the AI may reword every step. For recipes in English."),
    Option("CLEANUP_AUTO", CLEANUP, "bool", False, "Apply clearer steps by itself",
           "Put new steps on the recipe without asking, but only when there is nothing to check: no warning, and the "
           "AI added nothing, also not without saying so. The rest still waits for you. Each one can be undone."),
    Option("STEP_NAMES", CLEANUP, "choice", "off", "Suggest step names",
           "The AI suggests a short name for steps, like Bake, which Mealie shows instead of Step: 8. The step text stays. "
           "off = never; missing = only steps without a real name; all = every step. You approve each one. Needs the AI.",
           choices=STEP_NAMES_MODES),
    Option("STEP_SECTIONS", CLEANUP, "bool", False, "Also suggest section titles",
           "For recipes with 6 or more steps and clear parts, such as Dough and Filling. Only while step names are on."),
    Option("STEP_TIMES", CLEANUP, "bool", False, "Fill in step times",
           "Mealie has a field for the time of a step and shows it with the step. When a step of a new recipe says one, like Bake for 25 to 30 minutes, "
           "Companion fills it in: 25 minutes, the lower number, as Mealie does. A time that is there stays, and a step where it is not certain "
           "gets none. No AI needed. Only for recipes in English. While a suggestion for clearer steps waits for your OK, this waits too."),
    Option("LINK_STEPS", CLEANUP, "bool", False, "Link ingredients to the steps as they are",
           "In new recipes, and in one done before once you edit it, link each ingredient to the step where it goes in. Mealie shows it under that step, and its amount changes with the servings. "
           "The words of the steps stay. Only where it is certain, so many get no link, and a recipe that has any link already is left alone. "
           "No AI needed. Only for recipes in English. While a suggestion for clearer steps waits for your OK, this waits too."),
    Option("TITLE_REMOVE_WORDS", CLEANUP, "text", "", "Words to take out of names",
           "Words or phrases to take out of the names of new recipes, with commas, for example: Recipe, Easy, The Best. "
           "Empty = off. No AI needed. Mealie makes a new web address from a new name, so old links and bookmarks to "
           "that recipe stop working.", empty_is_off=True),
    Option("TITLE_REMOVE_WHERE", CLEANUP, "choice", "ends", "Where to look for them",
           "ends = only at the start or the end of the name; anywhere = also in the middle.", choices=TITLE_WHERE_MODES),
    Option("TITLE_TIDY", CLEANUP, "bool", False, "Fix names in capitals and odd names",
           "GRANDMA'S BEST BBQ RIBS!!! becomes Grandma's Best BBQ Ribs! in new recipes. Also a name without any capitals, doubled "
           "spaces, codes like &amp; and a loose dash at the start or the end. Other names stay as they are, and so does one where "
           "it is not certain. No AI needed. If the words or signs change, old links and bookmarks to that recipe can stop working."),
    Option("TITLE_APPLY", CLEANUP, "choice", "ask", "Change names",
           "ask = a new name waits for your OK on the Waiting page; auto = new recipes get it without asking, and you "
           "can undo it. Mealie makes a new web address from a new name, so old links and bookmarks to that recipe "
           "stop working.", choices=TITLE_APPLY_MODES),

    Option("EASY", EASY, "bool", False, "Easy to follow copies",
           "Make a second copy of a recipe with one thing to do in every step. You approve each one; the original is not "
           "changed. Experimental: read a version before you cook from it. Needs the AI."),
    Option("EASY_FOR", EASY, "choice", "chosen", "For which recipes",
           "chosen = only the ones you ask for on the page Easy to follow; new = also every new recipe.",
           choices=EASY_FOR_MODES),
    Option("EASY_STYLE", EASY, "choice", "standard", "How short",
           "standard = single actions; adhd = as few words as possible, with small things that belong together in one step.", choices=EASY_STYLES),
    Option("EASY_NAME", EASY, "text", "(Easy to follow)", "Added to the name", "Put behind the recipe's name in the copy."),
    Option("EASY_TAG", EASY, "text", "Easy to follow", "Tag of the copies", "Put on every copy."),
    Option("EASY_COOKBOOK", EASY, "text", "Easy to follow", "Cookbook",
           "A Mealie cookbook that shows every recipe with that tag. Made once, never changed. Empty = none.",
           empty_is_off=True),
    Option("EASY_TIMES", EASY, "bool", False, "How long it takes, at the top",
           "A line above the first step of a new copy: the total time, and the hands-on time when Companion worked it out with the "
           "tags. Both are \"about\". When the time is not known well enough there is no line."),
    Option("EASY_BREAKS", EASY, "bool", False, "Show where you can take a break",
           "A line above a step of a new copy: \"You can stop here and go on later\", where the recipe itself says so (overnight, made ahead, or 4 hours or more in the fridge). When it is not certain there is no line."),
    Option("EASY_WORDS", EASY, "bool", False, "Explain cooking words",
           "A line above the step of a new copy where a cooking word is used first, such as \"Simmer: small bubbles, not a full boil\". From a fixed list, no AI. When it is not certain what a word means there, there is no line."),
    Option("EASY_CHECK", EASY, "bool", True, "Remind to check the time and the sign",
           "A line above the first step of a new copy that has both, such as \"25 minutes, until golden\": \"Check both before you go on: the time, and what comes after “until”\"."),
    Option("EASY_SYNC", EASY, "choice", "ask", "When one of the two is edited",
           "When the ingredients, the order of the steps, a time or a temperature change in the original or in its copy: "
           "ask = the same change for the other one waits for your OK, each change on its own; off = do nothing; auto = do it without asking. "
           "Warning: auto changes recipes that nobody looked at, the original too. It only does so while Companion has a Mealie backup "
           "from the last 24 hours (Back up Mealie), and asks otherwise.", choices=EASY_SYNC_MODES),
    Option("EASY_SYNC_WHERE", EASY, "choice", "both", "Where auto may write",
           "both = the copy and the original, so your original recipe is changed too; to-copy = only the copy; "
           "to-original = only the original. What it may not write still asks. Only for auto.", choices=EASY_SYNC_WHERE_MODES),

    Option("MEASURE_STEPS", MEASURES, "bool", False, "In the steps",
           "Put the other measurement in brackets behind each one in the steps of new recipes: 350°F (175°C), 9x13-inch "
           "(23x33 cm), 1 cup (240 ml). Companion does the math, not the AI. While a suggestion for clearer steps waits for "
           "your OK, this waits too."),
    Option("MEASURE_LINES", MEASURES, "choice", "off", "In the ingredient lines",
           "In each ingredient's note, which Mealie shows small under the ingredient. Only where Mealie can't convert the line "
           "itself, see the next one. off = nothing; amount = what it comes to, "
           "(905 g) under 2 pounds beef, but Mealie does not change that when you change the servings, and it goes along to the "
           "shopping list; rule = (1 lb = 454 g), which is always right.", choices=MEASURE_LINES_MODES),
    Option("MEASURE_LINES_ALWAYS", MEASURES, "bool", False, "Also where Mealie can convert",
           "Mealie can show an ingredient in the other system by itself (its unit switch), when the unit has a standard value there. "
           "Cups, grams, pounds and nearly all other common units have one. false = those lines get no bracket, because Mealie does not convert the "
           "bracket and the same size would be there twice; true = they get one too. Steps and the note under the recipe always get them."),
    Option("MEASURE_NOTE", MEASURES, "bool", False, "In a note under the recipe",
           "One note with the ingredients in the other measurement, for the servings the recipe has."),
    Option("MEASURE_OTHER", MEASURES, "bool", True, "The other system",
           "What to add: metric to US and US to metric. 2 pounds (905 g), 500 g (1.1 lb), 350°F (175°C). Only where one of the "
           "three above is on, like the next ones. Any mix works, all in one bracket: 2 pounds (32 oz / 905 g)."),
    Option("MEASURE_ADD", MEASURES, "choice", "both", "Which one to add",
           "both = the other one, whichever the recipe uses; metric = only add grams, millilitres, cm and °C; us = only add "
           "ounces, pounds, cups, inches and °F. Only for the other system.", choices=DIRECTIONS),
    Option("MEASURE_SMALLER", MEASURES, "bool", False, "Smaller units",
           "The same amount in a smaller unit of its own system, metric or US: 1.4 kg (1400 g), 1.5 l (1500 ml), 2 lb (32 oz), "
           "1 quart (4 cups). Not cups to spoons."),
    Option("MEASURE_BIGGER", MEASURES, "bool", False, "Bigger units",
           "The same amount in a bigger unit of its own system, metric or US: 1500 g (1.5 kg), 2000 ml (2 l), 32 oz (2 lb), "
           "4 cups (1 quart). Only where people say it like that: not 200 g or 17 oz."),
    Option("MEASURE_GRAMS", MEASURES, "bool", False, "Cups to grams for known foods",
           "Add what cups weigh, for common baking foods: 2 cups flour (480 ml / about 250 g). Needs the ingredient lines (amount) or the note "
           "above to be on, and Volumes; not with us as the only one to add. From a fixed table, not the AI, so it is always about. Never in the steps, and nothing "
           "for a food that is not in the table or a line that says a weight already."),
    Option("BAKERS_PERCENT", MEASURES, "bool", False, "Baker's percentages",
           "For bread and other yeast or sourdough doughs, a note under the recipe with what each ingredient weighs against the flour: Flour 100%, water 65%, salt 2%. "
           "Only when every flour and the water or milk have a certain weight. Works without the other measurements."),
    Option("MEASURE_WEIGHTS", MEASURES, "bool", True, "Weights", "Add something to grams, kilograms, ounces and pounds."),
    Option("MEASURE_VOLUMES", MEASURES, "bool", True, "Volumes", "Add something to millilitres, litres, cups, pints and quarts."),
    Option("MEASURE_TEMPERATURES", MEASURES, "bool", True, "Temperatures", "Add °C to °F and °F to °C. Only with the other system."),
    Option("MEASURE_LENGTHS", MEASURES, "bool", True, "Lengths and pans",
           "Add cm to inches and inches to cm, also for pans. Only with the other system."),

    Option("AI_TAGS", TAGS, "bool", False, "AI tags",
           "Give new recipes a category and tags from the tag list. Needs the AI."),
    Option("TAG_CLEANUP", TAGS, "choice", "approve", "Tidy tags",
           "After you checked the list of existing tags: off; recipes = take junk and double tags off recipes; "
           "approve = also ask you before deleting unused ones; auto = also delete unused ones without asking.",
           choices=TAG_CLEANUP_MODES),
    Option("TIDY_WITHOUT_AI_TAGS", TAGS, "bool", False, "Tidy tags also when AI tags is off",
           "Tidying needs no AI. On = it also works while AI tags is off, by the list you checked and as Tidy tags says: new recipes, and older ones "
           "if you chose that. Off = nothing is tidied by itself while AI tags is off."),

    Option("AI_BASE_URL", AI, "url", "", "AI address",
           "Any OpenAI-compatible server, for example a local Ollama: http://192.168.1.20:11434/v1. "
           "Empty = AI off."),
    Option("AI_MODEL", AI, "text", "", "AI model", "The model's name on that server, for example qwen3:8b."),
    Option("AI_API_KEY", AI, "text", "", "AI key", "Only if your AI server asks for one.", secret=True),
    Option("AI_TIMEOUT_SECONDS", AI, "int", 180, "Longest AI answer",
           "Seconds for one whole answer, loading the model included.", minimum=10),
    Option("AI_MAX_TOKENS", AI, "int", 0, "Room for one AI answer",
           "In tokens, thinking included. 0 = Companion's own limit for each question (600 to 4096). More helps an AI that thinks long before it "
           "answers; it must fit in what the model can hold. An answer that is cut off is asked once more with twice the room.",
           minimum=0, maximum=100_000, unit="tokens"),
    Option("AI_CONTEXT", AI, "int", 0, "What the AI can hold (Ollama)",
           "In tokens: the question and the answer together. Only for an Ollama server; others are asked as before. 0 = what the server has itself. "
           "Too small and long recipes don't fit, too big and the model needs more memory or gets slow.",
           minimum=0, maximum=1_000_000, unit="tokens"),
    Option("AI_EXTRA", AI, "text", "", "Extra AI settings",
           "For what only some AI services know: one JSON object that goes along with every question, for example "
           '{"reasoning_effort": "none"} (no long thinking first). Not for the model, the question, or the form and length of '
           "the answer: Companion sets those. Never put a key or password in it: this is shown on the page and in the history."),
    Option("AI_TAG", AI, "text", "AI enhanced", "AI tag",
           "Put on a recipe when an AI change is written to it. Empty = no tag.", empty_is_off=True),
    Option("AI_UNAVAILABLE", AI, "choice", "wait-then-continue", "When the AI does not answer",
           "Parsing always goes on. wait-then-continue = recipes wait for the AI up to AI_WAIT_HOURS; "
           "wait = until it is back; continue = they don't wait.", choices=AI_UNAVAILABLE_MODES),
    Option("AI_WAIT_HOURS", AI, "int", 6, "Wait for the AI", "Hours a recipe waits, with wait-then-continue.",
           minimum=1, unit="hours"),
    Option("AI_CATCH_UP", AI, "bool", True, "Catch up later",
           "Recipes that went on without the AI get their AI work once it is back."),
    Option("AI_ALERT_MINUTES", AI, "int", 30, "Tell me after",
           "Minutes a recipe has waited for the AI before the message “AI not answering” is sent. One message, and one when the AI is back. "
           "Make it shorter than AI_WAIT_HOURS: a recipe that went on without the AI does not wait any more.",
           minimum=5, maximum=1440, unit="minutes"),
    Option("AI_DURING_DRY_RUN", AI, "bool", True, "AI in a dry run",
           "Also make AI suggestions while DRY_RUN is on. They change nothing in Mealie."),
    Option("AI_HELPER_URL", AI, "text", "", "AI helper",
           "The http:// or https:// address of a program of your own that can start and stop the AI. Companion tells it when it needs the AI and when "
           "it is done. See docs/API.md. Empty = off.", secret=True),
    Option("AI_HELPER_KEY", AI, "text", "", "AI helper key", "Only if your helper asks for one. Sent as Authorization: Bearer.", secret=True),
    Option("AI_HELPER_DONE_MINUTES", AI, "int", 10, "Tell the helper it is done after",
           "Minutes in which nothing waited for the AI and nothing was asked. Then the helper may stop it.", minimum=1, maximum=1440, unit="minutes"),

    Option("NOTIFY_URL", NOTIFICATIONS, "text", "", "Where to send messages",
           "ntfy, a webhook or any Apprise address. Example: ntfys://ntfy.sh/your-topic. Several (at most 5): with a space between them. "
           "problems= or news= right before an address: only that kind goes there.", secret=True),
    Option("NOTIFY_LEVEL", NOTIFICATIONS, "choice", "warnings", "What to send",
           "Each level adds to the one before: problems, warnings, review (something waits for you), "
           "activity (everything).", choices=NOTIFY_LEVELS),
    *(Option(key, NOTIFICATIONS, "choice", "auto", _EVENT_TEXT[event][0],
             f"{_EVENT_TEXT[event][1]} auto = follows NOTIFY_LEVEL (from {NOTIFY_EVENTS[event]}).",
             choices=NOTIFY_SWITCHES) for key, event in _EVENT_KEYS.items()),
    Option("NOTIFY_GROUPING", NOTIFICATIONS, "choice", "per-check", "Messages about recipes",
           "per-check = one message per check; per-recipe = one per recipe.", choices=NOTIFY_GROUPINGS),
    Option("NOTIFY_SUMMARY", NOTIFICATIONS, "bool", False, "Daily summary", "One message a day with the totals."),
    Option("NOTIFY_SUMMARY_TIME", NOTIFICATIONS, "time", "08:00", "Time of the summary",
           "24-hour time, in the container's time zone (TZ)."),
    Option("NOTIFY_PEOPLE", NOTIFICATIONS, "bool", True, "Messages for everyone",
           "Everyone with access to Companion may set up messages to their own phone, under their name in the menu. "
           "They only hear about things they may do."),
    Option("NOTIFY_SERVERS", NOTIFICATIONS, "servers", "", "Other servers for people",
           "People who are not admins can only use well-known services such as ntfy.sh, Discord and Telegram. Add your "
           "own servers here, with commas: ntfy.example.com or 192.168.1.20:8080. Or a whole type of service, such as "
           "matrix://. Only add what you trust: Companion sends messages there for them."),

    Option("PUBLIC_ADDRESS", WEB, "url", "", "Public address",
           "Only if you open Companion through a reverse proxy: the address you type, for example "
           "https://companion.example.com. Addresses Companion does not know are refused."),
    Option("TRUSTED_PROXY", WEB, "proxies", "", "Trusted proxy",
           "Only with a reverse proxy: its IP address or network, for example 172.18.0.5 or 172.18.0.0/16 "
           "(several: with commas). Then Companion sees who is really visiting."),
    Option("SIGNIN_TRIES", WEB, "int", 3, "Wrong passwords allowed",
           "After this many wrong tries, a name or visitor has to wait. At most 4: Mealie locks an account at 5.",
           minimum=1, maximum=4, unit="tries"),
    Option("SIGNIN_WAIT_MINUTES", WEB, "int", 15, "Wait after wrong passwords",
           "Minutes to wait then. After 4 wrong tries in a day for one name the wait is a day, "
           "so that Mealie does not lock the account.", minimum=1, unit="minutes"),
    Option("REMEMBER_DAYS", WEB, "int", 30, "Remember me lasts",
           "Days someone stays signed in who ticks “Remember me”, at most 30. 0 = nobody can. Fewer days also count for "
           "people who are signed in now.", minimum=0, maximum=30, unit="days"),

    Option("DRY_RUN", ADVANCED, "bool", True, "Dry run", "Show what would change, but change nothing in Mealie. Only Undo still works for real."),
    Option("DRY_RUN_PARTS", ADVANCED, "parts", "", "Keep in a dry run",
           "Only counts while the dry run is off: the parts named here, with commas between them, still only show what they would do. ingredients = "
           "amounts, units and foods, new foods too; measurements = the other measurements, step times and links without AI; steps = clearer steps and step names; "
           "tags = the AI's tags and tidying; easy = easy copies and keeping them the same; author = what the recipe's page says. Empty = none.",
           choices=tuple(DRY_PARTS), empty_is_off=True),
    Option("LEAVE_ALONE_TAG", ADVANCED, "text", "", "Leave recipes alone",
           "The name of a tag, for example Hands off. Companion never changes a recipe that has this tag in Mealie: no "
           "parsing, no tags, no clearer steps. Only Undo still works. Empty = no such tag.", empty_is_off=True),
    Option("ARCHIVE_TAG", ADVANCED, "text", "", "Archive tag",
           "The name of a tag for old or failed recipes, for example Archive. The page of one recipe then has a button that puts the tag on, "
           "or takes it off. Companion leaves a recipe with this tag alone, as with “Leave recipes alone”, and does not list it under Older recipes, "
           "What's missing, Same recipes or Source links. Mealie itself has no archive: its own list of all recipes and its search still "
           "show it. To keep it out of a cookbook, give that cookbook in Mealie a filter that leaves out this tag. Another name here, or "
           "none, changes nothing in Mealie: the tag stays on the recipes that have it, and Companion looks at them again when they are next changed. Empty = no archive.", empty_is_off=True),
    Option("ONLY_TAG", ADVANCED, "text", "", "Only recipes with this tag",
           "The name of a tag, for example Try this. While it is set, Companion by itself only works on recipes that have this tag in "
           "Mealie: handy to try it on a few. The others wait and are done when they get the tag, or when this is empty again. What you "
           "press for one recipe still works. “Leave recipes alone” goes first. Empty = all recipes.", empty_is_off=True),
    Option("ONLY_USERS", ADVANCED, "users", "", "Only recipes added by",
           "The ids of Mealie users, with commas: choose them by name on the settings page. While it is set, Companion by itself only works "
           "on recipes these people added. The others wait. With ONLY_TAG too, a recipe needs both. What you press for one recipe still "
           "works. “Leave recipes alone” goes first. Empty = everyone's recipes.", empty_is_off=True),
    Option("UNDO_DAYS", ADVANCED, "int", 30, "Undo is possible for",
           "Days. After that the old version of the recipe is thrown away: the change stays in the history, but can't "
           "be undone any more. 0 = keep it forever. More than 180 is a lot of old recipes to keep.", minimum=0,
           maximum=3650, unit="days"),
    Option("KEEP_AUTHOR", ADVANCED, "bool", False, "Keep the author of new recipes",
           "Mealie does not keep who wrote a recipe. true = Mealie reads the web page of each new recipe once more, and Companion keeps the "
           "author there with the recipe: the name, and the links and email address the author published. Mealie does not show it to "
           "readers; Companion does. Not in a dry run. For one recipe at a time: the page “From the recipe's page”."),
    Option("APPROVE_ALL", ADVANCED, "choice", "unused-tags", "Approve many at once",
           "Buttons on the Waiting page: off = always one by one; unused-tags = also delete all unused tags at once; "
           "everything = also approve all step suggestions, new titles, tag suggestions or new names at once. It asks if "
           "you are sure first.", choices=APPROVE_ALL_MODES),
    Option("POLL_SECONDS", ADVANCED, "int", 120, "Check every", "Seconds between two checks for new recipes.",
           minimum=10),
    Option("SETTLE_SECONDS", ADVANCED, "int", 60, "Leave new recipes alone for",
           "Seconds without edits before Companion touches a new recipe.", minimum=0),
    Option("RECIPES_PER_CHECK", ADVANCED, "int", 25, "Recipes handled per check, at most",
           "Companion does this many, the rest waits for the next check.", minimum=1, maximum=100, unit="recipes"),
    Option("ATTEMPTS_PER_RECIPE", ADVANCED, "int", 3, "Tries before a recipe is skipped",
           "When a recipe fails this many times, it goes on the skip list until someone edits it.", minimum=1, maximum=10,
           unit="tries"),
    Option("SELF_TEST_MINUTES", ADVANCED, "int", 60, "Test the parser every",
           "Companion checks that the parser still reads a simple line right. While it fails, it is tested at every "
           "check.", minimum=5, maximum=60, unit="minutes"),
    Option("STALE_SECONDS", ADVANCED, "int", 1800, "Unhealthy after",
           "Seconds without reaching Mealie before Companion counts as unhealthy. Longer than POLL_SECONDS.",
           minimum=60),
    Option("UPDATE_CHECK", ADVANCED, "bool", True, "Look for a newer version",
           "Ask GitHub twice a day whether there is a newer version of Companion, and show it on the page. Nothing about "
           "you or your recipes is sent, and Companion never updates itself. false = never ask."),
    Option("LOG_LEVEL", ADVANCED, "choice", "INFO", "Log detail", "How much the log shows.", choices=LOG_LEVELS),
)

# Which settings need an AI. Every option is in exactly one of these four (tests/test_options_ai.py).
AI_ONLY = ("AI_FOODS", "CLEANUP", "CLEANUP_LEVEL", "CLEANUP_LINKS", "CLEANUP_KEEP_CLEAR", "CLEANUP_AUTO", "STEP_NAMES", "STEP_SECTIONS",
           "EASY", "EASY_FOR", "EASY_STYLE", "EASY_NAME", "EASY_TAG", "EASY_COOKBOOK", "EASY_TIMES", "EASY_BREAKS", "EASY_WORDS", "EASY_CHECK", "AI_TAGS")
AI_BETTER = {"PARSER": "Mealie's AI can read the lines (openai).",
             "EASY_SYNC": "Companion's AI writes new words for a step that was reworded."}
NO_AI = ("MEALIE_BACKUP", "MEALIE_BACKUP_TIME", "MEALIE_BACKUP_KEEP", "MEALIE_BACKUP_CHECK",
         "RANGES", "MIN_CONFIDENCE", "REVIEW_TAG", "DONE_TAG", "CREATE_FOODS", "FOOD_NAMES", "MY_FOOD_NAMES", "RENAME_FOODS", "SPLIT_TWO_FOODS", "BACKFILL",
         "STEP_TIMES", "LINK_STEPS", "TITLE_REMOVE_WORDS", "TITLE_REMOVE_WHERE", "TITLE_TIDY", "TITLE_APPLY", "EASY_SYNC_WHERE",
         "MEASURE_STEPS", "MEASURE_LINES", "MEASURE_LINES_ALWAYS", "MEASURE_NOTE", "MEASURE_OTHER", "MEASURE_ADD", "MEASURE_SMALLER", "MEASURE_BIGGER",
         "MEASURE_GRAMS", "BAKERS_PERCENT", "MEASURE_WEIGHTS", "MEASURE_VOLUMES", "MEASURE_TEMPERATURES", "MEASURE_LENGTHS",
         "TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS",
         "DRY_RUN", "DRY_RUN_PARTS", "LEAVE_ALONE_TAG", "ARCHIVE_TAG", "ONLY_TAG", "ONLY_USERS", "UNDO_DAYS", "KEEP_AUTHOR", "APPROVE_ALL", "UPDATE_CHECK")
# Where a label makes no sense: addresses and sign-in, notifications, limits, the AI settings themselves.
NO_LABEL = (*(o.key for o in OPTIONS if o.group in (AI, NOTIFICATIONS, WEB)),
            "MEALIE_URL", "MEALIE_TOKEN", "MEALIE_LINK", "MEALIE_LINK_USE", "MEALIE_LINK_HOME", "NEW_FOODS_PER_RECIPE", "NEW_FOODS_PER_DAY",
            "POLL_SECONDS", "SETTLE_SECONDS", "RECIPES_PER_CHECK", "ATTEMPTS_PER_RECIPE", "SELF_TEST_MINUTES", "STALE_SECONDS", "LOG_LEVEL")
OPTIONS = tuple(replace(o, ai="only" if o.key in AI_ONLY else "better" if o.key in AI_BETTER else "none" if o.key in NO_AI else "",
                        adds=AI_BETTER.get(o.key, "")) for o in OPTIONS)
BY_KEY = {o.key: o for o in OPTIONS}
SECRET_KEYS = tuple(o.key for o in OPTIONS if o.secret)
PLAIN_KEYS = tuple(o.key for o in OPTIONS if not o.secret)
# Docker can also give these two as a file; only used when the values are copied.
FILE_KEYS = {"MEALIE_TOKEN_FILE": "MEALIE_TOKEN", "AI_API_KEY_FILE": "AI_API_KEY"}


def default(key: str) -> Any:
    return BY_KEY[key].default


# What YAML does not take as it is, or takes for the end of a line. (A JSON string leaves these in.)
_ESCAPE = re.compile("[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")
# Control characters: nobody types them, they come along with a paste. Tabs and line breaks are normal text.
_UNSEEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]")
_NO_WIDTH = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")  # fine in a name (emoji), never in a key or an address


def quoted(text: str) -> str:
    """Text for a YAML file, in quotes: reads back as exactly the same text (a JSON string is almost valid YAML)."""
    return _ESCAPE.sub(lambda m: f"\\u{ord(m[0]):04x}", json.dumps(text, ensure_ascii=False))


TAG_KEYS, TAG_CHARS = ("REVIEW_TAG", "DONE_TAG", "AI_TAG", "EASY_TAG", "LEAVE_ALONE_TAG", "ARCHIVE_TAG", "ONLY_TAG"), 100
_USER_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CANT_SEND = "it has a character in it that can't be sent (such as € or a curly quote), so the AI can't be asked. Copy the key again"


def can_be_sent(key: str) -> bool:
    """A key goes along in a header, which can only hold these characters."""
    try:
        key.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def unseen(o: Option, value: Any) -> str:
    """What is wrong with a new value that has a character in it nobody can see, or one that can't be sent, or a name of a tag
    that is too long, or "". (A long one from before keeps working.)
    Never quotes the value."""
    text = as_text(value).strip()
    if _UNSEEN.search(text) or ((o.secret or o.kind == "url") and _NO_WIDTH.search(text)):
        return f"{o.key} has a character in it that you can't see. Type it, or copy it again without what is around it"
    if o.key == "AI_API_KEY" and not can_be_sent(text):
        return f"{o.key} can't be used: {CANT_SEND}"
    if o.key == "AI_HELPER_KEY" and not can_be_sent(text):
        return f"{o.key} can't be used: it has a character in it that can't be sent (such as € or a curly quote). Copy it again"
    if o.key in TAG_KEYS and len(text) > TAG_CHARS:
        return f"{o.key} is too long for the name of a tag: at most {TAG_CHARS} characters"
    return ""


def check(o: Option, raw: str | None) -> Any:
    """The value for this text. None or empty text = the default. Raises ValueError with a
    message for the owner."""
    if raw is None:
        return o.default
    raw = raw.strip()
    if not whole(raw):
        raise ValueError(f"{o.key} has a character in it that can't be read")
    if not raw:
        return "" if o.empty_is_off else o.default
    if o.kind == "int":
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(f"{o.key} must be a whole number of {o.unit}, got {raw!r}") from None
        if o.minimum is not None and value < o.minimum:
            raise ValueError(f"{o.key} must be at least {o.minimum}, got {value}")
        if o.maximum is not None and value > o.maximum:
            raise ValueError(f"{o.key} must be at most {o.maximum}, got {value}")
        return value
    if o.kind == "float":
        try:
            number = float(raw)
        except ValueError:
            raise ValueError(f"{o.key} must be a number between 0 and 1, got {raw!r}") from None
        if not 0 < number <= 1:
            raise ValueError(f"{o.key} must be above 0 and at most 1, got {number}")
        return number
    if o.kind == "bool":
        if raw.lower() in _TRUE:
            return True
        if raw.lower() in _FALSE:
            return False
        raise ValueError(f"{o.key} must be true or false, got {raw!r}")
    if o.kind == "choice":
        if o.key == "CREATE_FOODS" and raw.lower() in _TRUE | _FALSE:
            return "any" if raw.lower() in _TRUE else "off"
        for c in o.choices:
            if c.lower() == raw.lower():
                return c
        raise ValueError(f"{o.key} must be one of {', '.join(o.choices)}, got {raw!r}")
    if o.kind == "time":
        hh, _, mm = raw.partition(":")
        if not (hh.isdecimal() and mm.isdecimal() and len(mm) == 2 and int(hh) <= 23 and int(mm) <= 59):
            raise ValueError(f"{o.key} must be a time like 08:00 (24-hour), got {raw!r}")
        return f"{int(hh):02d}:{mm}"
    if o.kind == "url":
        return _check_base_url(o.key, raw)
    if o.kind == "proxies":
        return ", ".join(str(n) for n in networks(raw, o.key))
    if o.kind == "servers":
        hosts, types = notify_servers(raw, o.key)
        return ", ".join([*sorted(h if p is None else f"{h}:{p}" for h, p in hosts), *sorted(f"{t}://" for t in types)])
    if o.kind == "parts":
        names = {p.strip().lower() for p in raw.split(",") if p.strip()}
        if not names <= set(o.choices):
            raise ValueError(f"{o.key} can have {', '.join(o.choices)}, with commas between them, got {raw!r}")
        return ", ".join(c for c in o.choices if c in names)
    if o.kind == "users":
        ids = {p.strip().lower() for p in raw.split(",") if p.strip()}
        if not all(_USER_ID.fullmatch(i) for i in ids):
            raise ValueError(f"{o.key} must be ids of Mealie users, with commas between them. Choose the people on the settings page")
        return ", ".join(sorted(ids))
    if o.key == "AI_EXTRA":
        return clean_extra(raw, o.key)
    if o.key == "TITLE_REMOVE_WORDS":
        return ", ".join(phrases(raw, o.key))
    if o.key == "MY_FOOD_NAMES":
        return ", ".join(check_own(phrases(raw, o.key, MY_FOOD_NAMES_MAX, fold=False), o.key))
    if o.key == "AI_HELPER_URL":
        return _check_helper_url(o.key, raw)
    if o.key == "NOTIFY_URL" and "://" not in raw:
        raise ValueError("NOTIFY_URL must start with a scheme such as ntfys://, https:// or discord://")
    return raw


def _check_helper_url(name: str, raw: str) -> str:
    """The address can hold a secret (the id of a webhook), so it is never quoted."""
    try:
        parts = urlsplit(raw)
        parts.port  # a bad port raises here
    except ValueError:
        raise ValueError(f"{name} is not a valid address") from None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{name} must start with http:// or https:// and name a host")
    if "@" in parts.netloc:
        raise ValueError(f"{name} can't have a name or password in it. Use AI_HELPER_KEY")
    if "#" in raw or not raw.isascii() or any(c.isspace() for c in raw):
        raise ValueError(f"{name} has a character in it that an address can't have")
    return raw


def phrases(text: str, name: str = "TITLE_REMOVE_WORDS", most: int = TITLE_PHRASES_MAX, fold: bool = True) -> list[str]:
    """The words and phrases from a list with commas, without empty or double ones. ``fold``: other capitals are the same one."""
    if "\n" in text or "\r" in text:
        raise ValueError(f"{name} must be one line, with commas between the words")
    out: dict[str, str] = {}
    for part in text.split(","):
        part = " ".join(part.split())
        if len(part) > TITLE_PHRASE_CHARS:
            raise ValueError(f"{name}: one entry is longer than {TITLE_PHRASE_CHARS} characters (put commas between them)")
        if part:
            out.setdefault(part.casefold() if fold else part, part)
    if len(out) > most:
        raise ValueError(f"{name} can have at most {most} entries, got {len(out)}")
    return list(out.values())


def networks(text: str, name: str = "TRUSTED_PROXY") -> list:
    """IP addresses and networks from a list with commas. A single address has no /32."""
    out = []
    for part in (p.strip() for p in text.split(",")):
        if not part:
            continue
        try:
            out.append(ipaddress.ip_address(part) if "/" not in part else ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise ValueError(f"{name} must be IP addresses or networks such as 172.18.0.5 or 172.18.0.0/16, "
                             f"got {part!r}") from None
        if "/" in part and out[-1].prefixlen == 0:
            raise ValueError(f"{name} must not trust every address ({part})")
    return out


def notify_servers(text: str, name: str = "NOTIFY_SERVERS") -> tuple[set[tuple[str, int | None]], set[str]]:
    """({(host, port or None for the normal ones)}, {type of service}) from a list with commas."""
    hosts, types = set(), set()
    for part in (p.strip().lower() for p in text.split(",")):
        if not part:
            continue
        if re.fullmatch(r"[a-z][a-z0-9]{1,20}://", part):
            if part[:-3] in ("http", "https", "json", "jsons", "xml", "xmls", "form", "forms", "apprise", "apprises"):
                raise ValueError(f"{name}: {part} would allow every address there is. Add the server itself instead")
            types.add(part[:-3])
            continue
        m = re.fullmatch(r"(?:[a-z]+://)?([a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)(?::(\d{1,5}))?/?", part)
        if not m or m[2] and not 0 < int(m[2]) < 65536:
            raise ValueError(f"{name} must be servers such as ntfy.example.com or 192.168.1.20:8080, got {part!r}")
        hosts.add((m[1], int(m[2]) if m[2] else None))
    return hosts, types


def _check_base_url(name: str, value: str) -> str:
    try:
        parts = urlsplit(value)
        parts.port  # a bad port raises here
    except ValueError:
        raise ValueError(f"{name} is not a valid address, got {value!r}") from None
    if any(c.isspace() for c in value):
        raise ValueError(f"{name} is not a valid address, got {value!r}")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"{name} must start with http:// or https:// and name a host, got {value!r}")
    if parts.query or parts.fragment:
        raise ValueError(f"{name} must not contain ? or #")
    value = value.rstrip("/")
    if name == "MEALIE_URL" and value.endswith("/api"):
        raise ValueError("MEALIE_URL is the base address, without /api at the end")
    if name == "PUBLIC_ADDRESS" and (parts.path.strip("/") or "@" in parts.netloc):
        raise ValueError("PUBLIC_ADDRESS is only https:// and a name, nothing after it")
    if name == "AI_BASE_URL" and value.endswith("/chat/completions"):
        raise ValueError("AI_BASE_URL is the base address (for example http://host:11434/v1), "
                         "without /chat/completions")
    return value


def as_text(value: Any) -> str:
    """A checked value as text that ``check`` reads back to the same value."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def as_yaml(o: Option, value: Any) -> str:
    """The same for a YAML line; text is quoted."""
    text = as_text(value)
    return quoted(text) if o.kind in ("text", "url", "time", "proxies", "servers", "users", "parts") else text
