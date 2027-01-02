# Changelog

All notable changes to Mealie Companion. Versions follow `v1.2.3`; betas `v1.2.3-beta.1`.

## Unreleased (dev branch)
**Going back to an older version:** once you saved a setting with this version, an older one does not know the new settings and refuses `settings.yml` and `secrets.yml`.
Nothing is lost: take the lines it names out of those files, or go forward again. Keep a backup of the settings from before the update.

### Added
- **Repair an import:** a new page, linked on Home and on the page of a recipe that needs it, for recipes that came in badly, such as from the text under a video: an ingredient as the title, or the whole
  method in one step. It lists what looks wrong, without AI and for recipes in English. You choose the changes of one recipe and see all of it before and after; only your yes changes it, with Undo.
  The words are moved, never rewritten, and a food that Mealie lacks is only added when you tick that. New ingredient lines are read afterwards like those of any new recipe.
  Recipes that are fine, but have a few foods in one garnish line, are on a list of their own: that line can become a line for each food.
  An Easy to follow copy can be repaired with its recipe (only where nobody changed it, with an Undo of its own), and "Run again" offers what was left out of an earlier repair. Tested with a made-up Mealie only.
- **Which features need the AI:** the settings pages mark what is "AI only", "Better with AI" or "No AI needed", and with no AI set up they say where something does nothing until
  one is: settings, the Tags pages, Waiting, Fill in the blanks and the "button in Mealie" box. The README has a table of all features.
- **Ingredients under the steps, without AI** (`LINK_STEPS`, Settings, Steps and titles, off): in new recipes, and in one that was done before once you edit it, an ingredient gets a link to the step where it goes in. The words of the steps stay.
  Only where it is certain, and never in a recipe that has a link already. Shown in the dry run first, with Undo. Only for recipes in English. Tested with a made-up Mealie only.
- **Tidy tags without the AI's tags** (`TIDY_WITHOUT_AI_TAGS`, Tags, Options, off): tidying by the list you checked also works while AI tags is off. On the page, changing it needs the
  right to delete tags, as "Tidy tags" does.
- **Sort your tags without an AI:** with no AI set up, "Sort my tags" (Tags, Tidy old tags, and `tags sort`) joins names that are the same but spelled differently (Potatoes and Potato, GlutenFree and Gluten Free). The rest is shown as
  "Not sorted" and stays, unless you choose to merge it or take it off.
- **The food list** (`CREATE_FOODS`, Settings, Ingredients): Companion can now add missing foods only when they are on a list of about 1500 common foods that comes with it, or on your own.
  "beetroot" becomes beet, and a food that Mealie has under another name of the list is used. The setting has three choices: never, only from the list, every food. New installations start with
  the list. Yours keeps what it did: `true` is every food, `false` is never, and when you never set it, it stays off. Tested with a made-up Mealie only.
- **A food that is not found waits for you, the rest of the recipe is done.** Waiting shows one card for each word: "I can't find “oerio”. Did you mean Oreo?" You say yes, add it as it is,
  give the proper name, or keep it as text. Your answer changes only the lines with that word, in all recipes that have it, and Companion remembers it. The guess comes from the
  spelling; with `AI_FOODS` on, the AI is asked once about a word that the spelling can't explain. A typing mistake that Mealie's parser looked past ("choclate") now waits too, where the
  line stayed as text before. Undo puts the line back and forgets the word. An easy copy follows as with any edit (`EASY_SYNC`). An answer for more than five recipes shows its progress and
  can be stopped. Tested with a made-up Mealie and a made-up AI only.
- **The page Food list**, linked on Home and in Settings beside "Create missing foods": find a food, add your own with other names, block a food, change or forget learned words, put a whole
  group of the list into Mealie after a question, and your own list as a text file. Tested with a made-up Mealie only.
- **One way of writing food names** (`FOOD_NAMES`, Settings, Ingredients, Advanced options): a food that Companion adds to Mealie is now written with small letters, and names keep their
  capital: "Olive Oil" becomes olive oil, "greek yogurt" becomes Greek yogurt. You can also choose everything small, Every Word, First word, ALL CAPITALS, or `as_written`: as before, just
  as the recipe has it. Foods that are in Mealie already keep their name.
- **Names of foods:** a new page, linked on Home, that lists the foods in Mealie that are not written the way you chose, and renames those you tick after a question. Only capitals change, no
  recipe is written, and a food with a twin is left alone. The names from before are saved first: there is Undo, and one button puts all original names back. Tested with a made-up Mealie only.
- **Rename foods by itself** (`RENAME_FOODS`, Settings, Ingredients, Advanced options, off): all foods in Mealie follow `FOOD_NAMES`, also those that come in later. Settings says how many
  that are first, and so does the question before you restore a backup of the settings. Before more than 20 at once Companion makes a backup of Mealie. Tested with a made-up Mealie only.
- **My own names** (`MY_FOOD_NAMES`, Settings, Ingredients, Advanced options): brands and names in foods that Companion does not know, such as Fage or Club House. They are written just as you type them.
- **Original names of foods in Companion's backup file:** the names from before Companion renamed any can come back when its data folder is lost. A part of its own when you restore, only for the
  same Mealie, and never over other names that are there unless you choose that. A backup file can now be up to 8 MB; before, the page refused one above 64 kB.
- **Go on without a backup of Mealie:** when Companion wants to rename more than 20 foods by itself and can't make a backup of Mealie, the page Names of foods has a button to do it anyway, that one
  time, after a clear warning. By itself Companion still waits, also for the few that are left when you stop it halfway. Tested with a made-up Mealie only.
- **A smooth pause of the AI:** when your own program says `paused`, Companion asks the AI nothing any more, not even between two questions about one recipe. What was cut off is
  not a failure: it waits, and goes on by itself after `back` or when the pause ends. That now also counts for buttons on the pages and jobs of access keys, which used to fail. They say
  that they wait and why, can be stopped, and wait at most 12 hours. For programs: `busy` and `can` in the answer of `POST /api/v1/ai` (`ai_busy` and `ai_can` in the status), `"wait": true` for a
  job during a pause, and `waiting_for_ai` in a job. The whole order is in docs/API.md, "Pause until something is done". Tested with a made-up AI only.
- **Import files:** a new page, linked on Home, that makes recipes from many PDFs or photos at once, with the AI that is set up in Mealie (v3.33.0 can do this). Each file is a
  recipe, or all together are one. You say yes to a list first, can stop in between, and see for each file how it went. Nothing is ever sent twice by itself.
  Tested with a made-up Mealie only, not with a real one yet. It has its own permission, “Import files”: only admins have it at first.
- **Archive old or failed recipes** (`ARCHIVE_TAG`, under Advanced options, empty = off): the page of one recipe gets a button that puts a tag on it, or takes
  it off, with a question first and Undo. Companion leaves archived recipes alone and out of its lists of things to do. Mealie's own list of all recipes and its
  search still show them; a cookbook in Mealie can leave the tag out. Tested with a made-up Mealie only, not with a real one yet.
- **Fill in the blanks:** a new page, linked on Home and on What's missing, for units without a standard value (so that Mealie can convert them) and foods without a
  shop label (for the shopping list). Rules suggest what is certain, and the AI can suggest a label for the other foods, only from your own labels. You tick what you
  want and say yes to a question. Only blanks are filled, with Undo on the same page. Tested with a made-up Mealie only, not with a real one yet.
- **A button in Mealie: Send to Companion:** opens a recipe in Companion, where you ask the AI for clearer steps, step names, an Easy to follow copy or tags for just
  that recipe. What it suggests waits for your OK. Settings shows what to fill in under Recipe actions in Mealie. After signing in you go on to that recipe.
- **Clear steps are left alone** (`CLEANUP_KEEP_CLEAR`, Settings, Steps and titles, Advanced options, on): with clearer steps, a step that is short and clear already keeps its own
  words, and a choice or swap ("milk, cream or yogurt", "2 hours or overnight") stays word for word while the rest of a messy step may get shorter. Rules decide this, not the AI. For English.
- **Let the AI find the food** (`AI_FOODS`, Settings, Ingredients, off): for a food name that Mealie does not have like that, the AI may pick one that is there
  already. "dry lavender buds" becomes lavender, with "dry, buds" in the note. It never makes a food, the dry run marks such lines, and undo takes it back.
- **Clearer times in new Easy to follow copies:** "25 minutes until golden" gets a comma: "25 minutes, until golden". Above the first step that has
  a time and such a sign stands "Check both before you go on: the time, and what comes after “until”". `EASY_CHECK=false` leaves that line out.
  Copies you have already stay as they are.
- **Only recipes with one tag** (`ONLY_TAG`, under Advanced options, empty = all as before): Companion by itself then only works on recipes
  that have this tag, handy to try it on a few. The others wait and lose nothing. Home says when it is on.
- **Only recipes of some people** (`ONLY_USERS`, under Advanced options, nobody = all as before): tick Mealie users, and Companion by itself
  only works on recipes they added. The others wait and lose nothing. With `ONLY_TAG` too, a recipe needs both.
- **Keep some parts in a dry run** (`DRY_RUN_PARTS`, under Advanced options, none = all as before): with the dry run off, the parts you tick, such as
  tags or clearer steps, still only show what they would do.
- **What the AI can hold** (`AI_CONTEXT`, Settings, AI, Advanced options): the context size for an Ollama server. 0, the default, is as before.
- **Messages to more than one place:** `NOTIFY_URL` takes up to 5 addresses with a space between them, such as ntfy and a webhook. `test-notify` says for each one if it works.
  With `problems=` or `news=` right before an address, only that kind goes there.
- **A list of addresses for other services** in the README (Discord, Telegram, Gotify, Pushover, Matrix, Slack, email, Home Assistant), and a script
  for Unraid's own notifications. Checked with a stand-in, not with real accounts.
- **A link to the recipe** in household messages about one recipe, when a public or home address of Mealie is set. With ntfy a tap on the message opens it.
- **A tag for what is done** (`DONE_TAG`, empty = none): each recipe whose ingredients Companion does from now on gets it, so that you can find them in Mealie.
- **Room for one AI answer** (`AI_MAX_TOKENS`, Settings, AI, Advanced options): for a model that thinks long and gets cut off. 0, the default, is as before.
- **Three limits can be changed** under Advanced options: recipes handled per check (25), tries before a recipe is skipped (3) and how often
  the parser is tested (every 60 minutes, or more often).
- **Cooking words explained in easy copies:** `EASY_WORDS` (off) puts a line above the step of a new easy copy where a cooking word is used first, such as
  "Simmer: small bubbles, not a full boil". A fixed list of 40 words, no AI, and no line when the word may mean something else there. The text of the step
  stays as it is, copies you already have get no lines, and when steps change the line goes along with the word.
- **Cups to grams for known foods** (`MEASURE_GRAMS`, Settings, Measurements, off): "2 cups flour (480 ml / about 250 g)" in the ingredient lines and the note under the recipe.
  From a fixed table of common baking foods, not the AI. Any other food, and any line that is not certain, gets nothing.
- **Baker's percentages** (`BAKERS_PERCENT`, Settings, Measurements, off): a note under a bread dough, "Flour 100%, water 65%, salt 2%, yeast 1%". Only when every flour and the water or milk
  have a certain weight. When a dough gets none because one line is not clear, the Dry run page and the recipe's page here say which: "No baker's percentages: “dry yeast” is not linked to a food."
- **Download the history as a file** (History page, at the bottom): as CSV for a spreadsheet, or as JSON with the steps and ingredients before and after. It follows the filter and the search, and shows each person only what the page shows them.
- **Companion looks whether the AI is there**, every 5 minutes, without loading a model or costing anything. Home and `ai` in the status go by it, instead of saying
  "ready" until a recipe needs the AI. New in the status: `ai_last_seen` and `ai_waiting`. Tested with a made-up AI only, not with a real one yet.
- **When to tell you that the AI stays away** (`AI_ALERT_MINUTES`, Settings, AI, Advanced options): 30 minutes, as it was.
- **A program of your own can say that the AI can't be started** (`"state": "failed"` at `POST /api/v1/ai`), with a reason, and when it will speak again
  (`again_within`). Home, and the message about waiting recipes, say why, and that nothing was heard from it.
- **Documentation of the addresses for access keys** in `docs/API.md`, with examples and a sample helper for the computer that runs the AI.
- **`POST /api/v1/ai` also takes `"state": "alive"`** (only that your program still runs), and its answer has `ai_waiting`: how many recipes wait for the AI.
- **Companion can call a program of your own when it needs the AI, and when it is done** (`AI_HELPER_URL`, `AI_HELPER_KEY`, `AI_HELPER_DONE_MINUTES`; Settings, AI,
  Advanced options, off): to wake a computer, or start and stop the AI, with Home Assistant, a script or a cloud function. With a button to send a test.
  `docs/API.md` has a new chapter "Control your AI" with every way to do this. Tested with a made-up helper and a made-up AI only.
- **`GET /api/v1/waiting` takes `kind`, and `GET /api/v1/history` takes `since`**, to get only what you want.
- **A description of the addresses for access keys** (OpenAPI), at `/api/v1/openapi.json` with a key, and in the repo as `companion/web/openapi.json`.

### Changed
- **The menu on the left** is as high as the page and starts at its edge, and the soft orange glow comes from behind it. On a phone it comes from the menu at the bottom.
- **Stop on Home is always there**, also when Companion is not busy and nothing waits, for example just before you end the dry run.
- **"Salt and pepper to taste" becomes two lines** (`SPLIT_TWO_FOODS`, Settings, Ingredients, Advanced options, on): one for salt and one for pepper, both linked, each with "to taste".
  Only without an amount and when Mealie has both foods; the dry run shows both lines, and undo makes it one line again. A step that links to the line links to both.
  Tested with a made-up Mealie only, not with a real one yet.
- **A clear line with words in brackets is no longer left as text:** when the parser is just not sure enough of "2 Tbsp sour cream (or Greek yogurt)", Companion
  asks it once more without the bracket. Only when that is sure, with the same amount, unit and food, the line is linked, with "or Greek yogurt" in the note.
  The same without brackets, as in "1/3 cup neutral oil or melted butter", when the first is surely a whole name ("almond or peanut butter" stays text), and for a food that is new in Mealie.
  "3 cups chicken or beef stock" is judged as "3 cups chicken stock", and "Salt and pepper to taste" as "Salt to taste" and "pepper to taste". Each has to be sure by itself; the limit is the same.
- **"homemade" and "store-bought" are not part of a new food's name:** they go to the note. The note of a line has its words in the order of the line.
- **An alternative in the recipe becomes a substitute in Mealie:** "2 Tbsp sour cream (or Greek yogurt)" is linked to sour cream, with Greek yogurt behind Mealie's swap icon, and
  the words stay in the note. Only what the recipe says itself, and only foods that Mealie has. "Salt and pepper" no longer gets pepper as a substitute for the salt.
  Needs a Mealie that has substitutes (seen in v3.33); without them only the note. Tested with a made-up Mealie only, not with a real one yet.
- **"2 cups chicken or beef stock" is linked now:** to chicken stock, with beef stock as the substitute and "or beef stock" in the note. Also "lemon or lime juice" and "red or white wine",
  and three of them: "chicken or beef or vegetable stock".
  Only when Mealie has exactly one food with the whole name; else the line stays as text, as before. Stock and broth are the same only if Mealie's own names say so.
- **One unknown alternative no longer hides the others:** "butter, ghee or schmaltz" gets ghee as a substitute, also when Mealie has no schmaltz. All the words stay in the note.
- **Messages say which ingredient lines stay as text, and why:** at most two are named, in plain words, and a dry run says that nothing was changed.
- **Same recipes** knows that "salt and pepper to taste" on one line and as the two lines Companion made of it are the same. Only when the words are the same; amounts must
  still be equal. It reads all recipes once more at the next look.
- **Import files** says it when its list was damaged and started empty: the damaged list is kept, and its files stay as long as other files on the list, 7 days.
- **Clearer steps notice more that got lost:** "and vanilla if using" may not go or become "and vanilla", "if you like" and "if using" stay with their own food, and "gently stir"
  is also missed when the step was joined with one that folds. Such a step keeps the recipe's own words. For English. A new Easy to follow copy gets a line under “Check”.
- **Clearer steps keep small details that matter:** "room temperature butter" may not become "butter", "sift the flour" not "mix the flour", and "just begin to
  turn golden" not "golden". Also "gently stir", "cool completely", and "beaten eggs" or "grated cheese" when the ingredient line does not say it. Such a step keeps the recipe's own words, and the Waiting page says why. For English. A new Easy to follow copy that lost one gets a line under “Check” on the Waiting page.
- **Archive tag** and **Only recipes with this tag** are under Advanced options now (Settings, General), as this file said already.
- **A new name of a tag in the settings** can have at most 100 characters. A longer one you have already keeps working.
- **One bad step no longer costs all clearer steps:** when a few steps of the AI's answer fail the checks, only those keep the recipe's own words, and every check runs again
  on the result. The Waiting page says which steps and why, and such a suggestion always waits for your OK. It is still refused as a whole when more than
  half of the steps would have to go back, unless only small details ("sift", "room temperature butter") were lost.
- **Easier to set up, with all settings in one place:** the Unraid template and `compose.yaml` only have the port, the data folder and the user that owns it (for Compose also the time zone).
  Everything else is on the web page. Compose uses the ready-made image and needs no `.env` file any more. The settings you have stay as they are.
  A setting can still be given to Docker for the first start; after that, Docker values did nothing already.

### Fixed
- **"Pepper to taste" on its own is black pepper** when Mealie has that and no "pepper": Companion no longer makes a second food for it. Also "1/2 teaspoon freshly ground pepper". Not "1 pepper" or "red pepper".
- **Easy to follow copies after an undo of "salt and pepper" as two lines:** a later edit of that line could offer an update with pepper twice in the copy, and an edit of the salt in the copy one that
  took the pepper out of the original. Both waited for a yes. Now the copy gets the one line, and the other way is by hand.
- **README:** Pushover is paid after a trial and not tested by us; testers are welcome in issue 13.
- **Clearer steps: small additions of the AI need your OK.** With `CLEANUP_AUTO` on, new steps with something that the AI added without saying so ("discard the solids", "cover with foil", "wearing gloves") now wait
  for you. The Waiting page says what was added, also without that setting. It goes by a list, in English, so it does not notice everything.
- **Clearer steps and Easy to follow copies: more lost details noticed.** "In advance" and "ahead of time", "a little at a time" and "gradually", "one at a time" and "in batches" may not just go. In clearer steps that
  step keeps the recipe's words; an easy copy says it as a warning. The same in other words is fine: "slowly" for "a little at a time", "the day before" for "in advance". For English.
- **Import files: doubled step titles.** Mealie's AI can put the whole text of a step in its title too. Companion now takes such a title out of a recipe it just imported, with Undo. The step
  itself, a short name such as "Bake", and all other recipes stay as they are. Tested with a made-up Mealie only.
- **Other measurements next to words in brackets:** `1 cup (packed) sugar` now gets its other size too, `1 cup (240 ml) (packed) sugar`, also in an ingredient line. A temperature for another pan
  or oven gets its own: `350°F (375°F for glass)` becomes `350°F (175°C) (375°F / 190°C for glass)`. Any other bracket of the recipe's writer is treated as before.
- **Names of foods with an apostrophe:** "Olio d'Oliva" and "Huile d'Olive" now become olio d'oliva and huile d'olive. A place keeps its capital: piment d'Espelette, jambon d'Auvergne.
- **Waiting: no Approve where it would be refused.** A suggestion for a recipe with your `LEAVE_ALONE_TAG` says so now, like an archived one, instead of a button that was refused.
  That also counts for an easy copy with such a tag. When a change can go two ways, only the way to the recipe with the tag is off.
- **Import files** says how many files were not sent when its list was damaged while they were being sent.
- **"5 more minutes" is read as a time.** Before, Companion did not notice when the AI lost it, and refused "5 more minutes" for "another 5 minutes".
  Step times (`STEP_TIMES`) read it too, but never fill in only a part: "Cook 5 minutes, turn, cook 5 more minutes" gets no time.
- **"16 oz. package cream cheese" no longer stays text** because Mealie calls the unit "pack": package, pack and pkg are one unit now. The size is never lost. When the parser makes
  16 packages or 1 package of it, the line becomes 16 ounces, with "package" in the note.
- **"Salt and pepper to taste" also becomes two lines when Mealie only has "black pepper"** and no "pepper": next to salt, that is the pepper that is meant.
- **"1/3 cup olive oil or melted butter" gets butter as a substitute** in Mealie, also when the parser does not name one: only when the line ends with one other food that Mealie has.
  "Almond or peanut butter" and "milk or dark chocolate" are not certain, so there the words only stay in the note.
  "16 pack slider rolls" and "12-pack rolls" stay text: that is one pack of 16, not 16 packs.
- **A step name that only repeats the step** (as in recipes that Mealie's AI makes of a PDF) counts as no name, so Companion suggests a short one.
- **The dry run says why a bread has no baker's percentages yet** when one of its foods is new in Mealie.
- **The question when you turn the dry run off** now names the parts that stay in one, as you ticked them in the same save. It names recipes and new foods only when the dry run of the ingredients
  really ends. With every part kept it says that Companion changes nothing by itself.
- **A remark behind a dash is no part of the food any more:** "1 lb Bread Crumbs — United Kingdom" becomes Bread Crumbs, with "United Kingdom" in the note. Only a dash with spaces around it
  counts, and only when it is clear: ranges, names with a hyphen and lines such as "Topping - sugar" are left as they were, and "1 cup butter - peanut" stays text when Mealie knows peanut.
- "ozs" is read as ounces, also for the other measurements. An old unit that Mealie does not have ("1/4 gill brandy") never ends up in the name of a new food: the line stays as text.
- **An AI server that can't be reached** (its PC is off or blocked) is now called that. Before, the message could name “Longest AI answer” and advise to raise it, which does not help.
- **Fill in the blanks** also suggests a shop label for cane sugar and vanilla.
- **Undo after “Do this one for real”** no longer says that someone edited the recipe when nobody did. With the other measurements on, Companion's two changes were noted in the
  wrong order, so Undo began with the ingredients. Now it begins with the measurements. A real edit still gets the warning. Changes noted before this version are read in the right order too, when what
  they say proves it. In doubt they keep their order, and Undo asks as before.
- **Undo data after a clock that ran far ahead** is thrown away after `UNDO_DAYS` again, not years later. Only when the changes themselves prove how old they are; in doubt it is kept.
- **What a recipe gets is named as it is:** the Dry run page and the log said "and baker's percentages" for every recipe when that setting was on.
  Now they, and the history, only name what this recipe gets.
- **Approve all** leaves out what can't be approved, and says how many and why, also beside the button: outdated, archived, or with your leave alone tag (that one was counted and then refused). What came of it is shown once, not on every visit.
- **A writer's own note titled “Ingredients in metric” stays.** Companion took it for its own list and removed it when it worked on the measurements of that recipe again.
- **`measure <recipe-slug>` after switching smaller or bigger units on or off:** done twice, the note under the recipe could disappear and a bracket no longer followed the settings.
- **Curry leaves are not curry:** a line with curry, lime, grape, celery or tomato leaves (and a few more), or with stem ginger, is no longer linked to the food without "leaves".
- **Clearer steps:** the AI can no longer turn "25 minutes until golden" into "25 minutes, or until golden", which says that the time alone is enough. And a step with
  "a few lumps remaining" is no longer refused as if "the remaining ..." was lost.
- **Clearer steps keep every choice:** "milk, cream or yogurt" could become "milk or cream", or "milk, cream and yogurt", without a word about it. The AI is now told to keep them all. When one is
  gone or it says "and" all the same, that step gets its old words back and the page says why; the other changes stay. Where that does not fit, there is a warning, and `CLEANUP_AUTO` leaves it to you.
- **Easy to follow copies keep every choice:** "milk, cream or yogurt" could become "milk or cream" there too, or be cut up into "Add the milk." and "Add the cream or yogurt."; "butter/oil" and
  "swap the butter for margarine" could lose a part. The AI is now asked again with the choice it lost, and if it stays wrong, the step keeps the recipe's own words. For English.
- **More choices are seen**, in clearer steps and easy copies: "one or two eggs" that became "two eggs", "or nothing at all", "(honey works as well)", "until a toothpick or knife comes out clean",
  and "salt and pepper" that became "salt or pepper". A comma more in "2 hours, or overnight" no longer brings the old step back. For English.
- **Messages through Apprise:** a long one now goes in parts (Discord, Telegram and Pushover refused or lost it), a `<` in a recipe's name
  no longer breaks Telegram or email, and errors and warnings are marked as such where the service shows it.
- **Only recipes with one tag:** a recipe that gets the tag while Companion is stopped no longer counts as having waited for the AI all that time, and the other recipes keep their own waiting time. `status` counts only the recipes that really wait for the AI.
- **Downloading a long history** takes far less memory: about 4 MB in place of 90 for 3000 changes. The file is the same.
- **Deleting an unused tag:** a tag that got another name in Mealie while it waited for your OK is not deleted on the old yes. If the new name is one to delete too, Companion asks again.
- Small ones about tags and pages: the AI can no longer ask for a new tag with code or a link in its name, and a serving size that can't be used is now listed under what was left out.
- **"Turn the dry run off?"** no longer says that you have not seen an example when the older recipes on the Dry run list are examples.
- **What's missing:** the servings that a recipe says itself can be filled in while the dry run is on too, with "Do this one for real" and a question first. Before, there was no button until the dry run was off.
- **A line that gets no food now says why** in the dry run and in the reports, such as “making new foods is off” or “its name has “buds” in it, a part of a plant”. Before, only some cases said so. Which foods are made, and the amounts, are as before.
- **A recipe whose web import found no steps** has one step that says “Could not detect instructions”. Companion no longer suggests that as the step's name, and Clean-up and Easy to follow leave such a recipe alone.
  A step that is just one of the ingredient lines gets no name either. Ideas that an older version made from only that step go off the Waiting list by themselves.
- **"Ask again" always gets an answer:** when Companion's checks refused the AI's new idea, or the AI had none, nothing appeared and nothing was said. Now Waiting and Home say that the new idea was not used and why.
  It goes away when the recipe changes, when a new idea waits, or after a week.
- **Easy copies keep how far something goes:** "cool completely" could become "cool". An answer that loses "completely", "fully", "thoroughly" or "all the way" is asked again, and then the recipe's own words are used.
  Other words for the same are fine ("until cold", "until dissolved"). Copies made before stay as they are.
- **A Mealie that answers without an end can no longer keep Companion waiting for ever.** Every request to Mealie now has a limit for the whole answer: 2 minutes for most, 5 for each page of a list, 3 to 3½ for photos, web pages and merging,
  11½ for making a backup and 35 for fetching one to check it. Before, each byte that came in started the wait again. Companion hangs up, says so in the log and on the page, and tries again later. A change that was sent may have been saved all the
  same: Companion reads the recipe first, and never asks twice for a new food, a merge or a copy.
- **Undo after Companion was stopped in the middle of a change:** when Mealie had saved that change and the same kind of change was made again later, Undo said there was nothing to undo. It now goes all the way back.
- Small ones: a notification server that answers very slowly holds Companion up for 15 seconds at most; `eval` with a list file that is not there says so.
- **A daily summary set for just before midnight** (23:59) was skipped on most days, because the next look came after midnight. It now comes up to two hours late. A clock that was wrong for a while no longer gives a second summary on the same day.
- **A full disk no longer makes Companion skip new recipes.** Three checks on a full disk, or with a data folder it could not write, and a new recipe was skipped until someone edited it, while Home said "All good". Now recipes wait and
  lose no try, nothing is changed in Mealie, Home, `status`, the health check and an alert say what is wrong, and it goes on by itself when there is room. The AI is not asked again and again for an answer that can't be kept.
  For recipes that an older version skipped this way: `process <recipe-slug>` (README, "When the disk is full").
- **The service goes on after any error in a check:** it logs it, counts the check as failed and looks again at the next one. Before, two damaged things at once could end it.
- When Mealie's answer is not what was sent and the disk is full at that moment, writing now stops too. A `writes-stopped.json` without a reason in it, or empty, counts as stopped.
- A recipe that was skipped and then done with `process` goes off the list of skipped ones.
- **A list of easy copies that can't be read stops only Easy to follow.** Before, no recipe was done at all. It is never taken for "no copies": what needs the list waits, also a new recipe with the name of an easy copy, and Home says which file it is.
- **A change after such an undo no longer hides it:** when Companion could not note an undo (or "Put back") and then changed the recipe again, the older change could not be undone any more, or Undo asked about an edit that nobody made.
- Clearer steps and easy copies: a "not" that moves between two foods with a word in common ("the salt" and "the salted butter", "the cream" and "the cream cheese") is noticed too.
- **An undo on a full disk is no longer forgotten.** When Mealie had taken the undo and Companion could not note it, the next undo said that someone had edited the recipe. Now it sees that the recipe is
  already as it was before, says so and notes it. Mealie's answer is checked too when the note fails.
- **A damaged line in the history costs only that line.** A line that was cut off (power, full disk) made the whole History page, `history` and `undo` stop working, and the next line was lost with it.
- **Reject and "Leave as is" now wait for an approval that is being written.** Before, the page or the command could say "nothing is changed" while the change was on its way to Mealie.
- Waiting on a phone: a tag of one very long word no longer makes the page scroll sideways.
- **A waiting tag suggestion could put "Vegan" on a recipe with bacon:** when someone changed the ingredients after the AI looked, Approve still added the diet tags. The diet and alcohol checks (and your "never" list) now run again at that
  moment, also for a new name that you approve. Nothing is written then, and the message says which tag is wrong.
- **A very slow AI server can no longer keep Companion waiting without end:** “Longest AI answer” (`AI_TIMEOUT_SECONDS`) now counts for the whole answer. Before, it started again with every bit the server sent, and all other
  questions to the AI and new recipes waited behind it. Companion hangs up, says so in the log and on the page, and tries again later. If your AI is only slow, raise that setting.
- **Easy copies: an ingredient no longer stands under the wrong line** when its name is part of a longer one: "butter" was also shown under "Stir in the peanut butter." (sugar and brown sugar, milk and coconut milk, egg and eggplant).
  It is shown once now, where it is used first, and again only for a part of it ("the rest of the butter"). When no line surely says it, it is under none of them; before, it went under the first one.
  An answer of the AI that lost the butter and kept the peanut butter is refused. Copies made before stay as they are.
- **A "not" that the AI added or moved is noticed:** "Add the sugar" could become "Do not add the sugar", and "Do not stir. Add the milk." "Stir. Do not add the milk.", and with `EASY_SYNC=auto` or `CLEANUP_AUTO=true` that could be written
  without asking. For easy copies such an answer is refused, as is one with a warning more or less. Clearer steps are refused when a "not" is lost or moved, and wait for you when one was added. `EASY_SYNC=auto` also asks when the AI wrote a step with a warning again. English only.
- Easy copies: the oven no longer goes on before a long wait ("chill for 4 to 12 hours", "until doubled", "the next day"). The line stands behind the wait, also when a sync brings a new or longer wait; where the recipe itself heats the oven first, its order stays. Clearer steps that would heat the oven before such a wait are refused. "Chill 1 hour, then bake at 350°F" becomes two actions, with the oven line between them; a line that waits and then bakes and can't be cut
  ("After chilling overnight, bake at 350°F" or "Chill for 1 hour before placing it in the oven at 350°F") gets "Preheat the oven to 350°F only shortly before you need it." in front of it. A sync never puts the oven line behind the baking. A copy made before keeps its order: make its steps again.
- **Easy copies: a sync no longer loses what a step does beside heating the oven.** After an edit to "Preheat the oven to 350°F and mix the dough", the copy lost "Mix the dough". Now only the oven part is left out when the copy says it already;
  a line such as "Preheat the oven to 350°F and place a rack in the middle" goes over whole and takes the place of the plain oven line. Your own words in the oven line are named on the card before they would go.
- Easy copies: when the AI gives an action twice in the same words and the step says it once, or gives an action that only another step says ("Whip the cream to stiff peaks." beside "Fold in the cream."), it is asked again;
  if it stays wrong, the step keeps the recipe's own words. Nothing is taken out of the AI's answer. A double stays when the step may mean it ("2 minutes on the other side", or an ingredient that no other line of the step uses).
- Easy copies: "Whole recipe: about ..." is no longer less than the times in the steps one after the other (the longer end of "20 to 25 minutes"), and it is rounded up. "While stirring" and "basting for the last 10 minutes" no longer keep a time out of it. What goes on at the same time ("while the dough rests", "in the meantime") counts only for what it lasts longer. No line for "20 minutes per pound",
  or when it is not certain which times go on together. A total that the recipe gives itself stays as it is. Lines in copies made before stay.
- **Wrong sizes and times for amounts in fractions:** "2 and 1/2 cups" was read as 1/2 cup, "1⁄2 cup" (with the slash many sites use) as 2 cups, and only one
  end of "1-1/2 to 2 cups" and "350°F-375°F" was seen. All of these are read right now, also for easy copies, step times and servings.
  Where it is not certain what is meant ("1 - 8 oz package", "1.500 g", "11/2 cups", "1:30 hours") nothing is added. The same goes for
  an amount with bold or a link inside it, "3 up to 4 cups", and an ingredient with more of its amount in the note ("plus 4 ounces"). A size behind an
  amount that isn't read gets no second one, and one that fits only a part of the amount is reported as not matching. New steps from the AI are
  refused when amounts trade foods, or when a minus sign, "at least", "up to", "half of", "a side" or one end of a range is lost. A bracket that an earlier version
  wrote stays until the amount in front of it is edited or the measurements of that recipe are made again.
- **Undo asks first in two more cases:** when Mealie's answer to a change was lost and someone edited the recipe after it, and when someone edited it
  between two changes by Companion. Before, such an edit was gone without a question.
- **Easy copies: values that change places:** when two temperatures, times or amounts of a step were swapped in Mealie, nobody was asked, and the next
  edit could go to the wrong one of the two. Now each value has its own place. When it is not certain which value belongs where, nothing is written and a
  card says to do it by hand. Copies that went out of step this way before are noticed too, and get such a card once.
- **Easy copies: which step is which:** a new step like an older one, or one about another food, could be taken for it: its number went to the wrong food, or it
  never arrived. Now that is a removed and a new step, unclear cases are by hand, a card is only done when both recipes say the same, and a yes never undoes another edit.
- Easy copies: "1 t" and "1 T" are a teaspoon and a tablespoon, "2 and 1/2 cups" and "1 and a half hours" are one number on the cards, and "overnight"
  changed to "for 2 hours" leaves a right sentence.
- **`set-cutoff --at` takes only a real date or time that has passed,** such as 2026-12-01. Anything else was taken before, and could make every old recipe
  count as new, or none ever again. A state file with such a cutoff now stops Companion with a message until it is set again.
- A step such as "Add 2 cups (110°F) water" no longer stops the measurements of that recipe.
- New steps from the AI are also refused when they change the heat ("low" to "high"), the rack, "covered", or a part of a food ("half the sugar"), or add "more than" or "at least" to an amount.
- A size that Companion put in a step no longer stays when the amount in front of it is edited to one it can't convert, such as "14 tablespoons".
- Servings are no longer offered for "Serves 2 dozen", "Serving size: 1 bar" or "This serves 2 purposes".
- An answer of the ingredient parser that is no proper answer leaves the line as it is, with the reason.

### Fixed (odd text)
- A character you can't see, pasted along with an AI key, a notification address or another setting, no longer makes the settings
  unreadable. Companion refuses it and says which box it is in. It also reads every settings file and tag list back before it replaces
  the old one: when that does not give the same values, nothing is replaced.
- A tag list without any tags, and names with line breaks or other odd text in `tags.yml`, are saved so that they read back the same.
  A backup file with such a list no longer stops the Tags pages.
- A backup file with text that can't be read is refused with a message. Before, the Backup page stayed broken until you signed out.
- A line break in the name of a recipe can no longer start a line of its own in the log, where it could look like a failed sign-in.
  Tracebacks are indented now.
- `/api/v1/`: odd addresses, text that can't be read and lists in lists in lists get a 400 with the reason, not a 500. The same in
  `settings.yml` and `tags.yml` gives the normal "is not valid" message.
- README: "Approve or reject" also allows making easy copies. That was so already.

### Added
- **What's missing: prep and cook time.** When Mealie has none and the recipe says it itself, such as “Prep time: 15 minutes”, the page shows those words with a button to fill it in, and Undo on the History page. No AI, nothing by itself, and
  no button when it is not certain (a range, “plus overnight”, two different times). After the update, the first look reads all recipes once more.
- **New releases of Mealie are tested by themselves:** GitHub starts each new release of Mealie, new and empty, lets Companion work with it (merging
  foods and units too) and throws it away. The result is one issue: it works, so the version can be added to the tested ones, or which checks failed. No server
  of a user and no AI is used. This is for the project; nothing changes in Companion itself.
- **Where you can stop and go on later:** `EASY_BREAKS` (off) marks the steps of a new easy copy where the recipe itself says so: made ahead,
  overnight, or 4 hours or more in the fridge. Plain rules, and no line when it is not certain: not when a later step may go back into the
  wait, not when an earlier step says that something is on the stove, and not for raw food outside the fridge. When a step is edited later,
  a line that no longer fits is offered to be taken off, and "Keep these lines" is only about the step as it is then.
- **How long an easy copy takes:** `EASY_TIMES` (off) puts a line above the first step of a new easy copy with the total and the hands-on
  time. Both are "about", and there is no line when the time is not known well enough.
- **Choose the AI model from a list:** Settings, AI has the button "Show the models on this server". Typing the name yourself still works.
  The saved AI key is only used for the address it was entered for; for another address you type it again. It waits 15 seconds at most, for
  one list at a time, so a slow server can't hold up the other pages.
- **Works with more AI services:** some refuse a request that names the exact form of the answer (a JSON schema). Companion then asks for
  plain JSON, and if that is refused too, only in words. Every answer is checked as strictly as before. `companion status` and Settings, AI
  say which way is used. Other errors (key, limit, unknown model) are never tried in another way.
- **Extra AI settings** (`AI_EXTRA`, empty): one JSON object that goes along with every question, for what only some services know, such as
  `{"reasoning_effort": "none"}`. It can't replace the model, the question, or the form and length of the answer. It is not secret.
- An AI server that repeats your AI key in an error or an answer: the key is now taken out before that is shown anywhere, also when only a part
  of a long answer is shown, or when the server writes the key in another way (as in JSON or a web address). The same for the Mealie token.
- An AI key with a character that can't be sent, such as € or a curly quote, is refused when you save it. One that is there already gives a
  clear message; before, the AI just never worked.
- **Foods that may be the same:** a new page, linked on Home and on What's missing, that lists foods and units Mealie has twice under almost the same name,
  with the reason and how many recipes use each. "Not the same" takes a pair off the list. An admin can merge one pair at a time. That can't be
  undone, so it asks first with the names of all recipes that change, needs a backup from the last 24 hours that opens, and compares every recipe
  before and after, and all other foods and units. The one that is kept gets the other names as aliases. Tested with a made-up Mealie only, not with a real one yet.
- **Is the backup good?** After Companion made a backup of Mealie, it fetches the file, looks whether it opens and how many recipes are in it,
  and deletes its copy. The Backup page and History say what was found. A damaged one gives a warning, is made again, and never costs you an
  older one. The Backup page has "Check" for each backup Companion made. `MEALIE_BACKUP_CHECK` (on) switches the check of new ones off.
  It says that the file opens, not that a restore will work.
- **See what Companion is doing, and stop it:** while Companion works by itself, Home shows the step, the recipe, a progress bar and
  what still waits. **Stop** finishes the recipe in hand and starts no other until someone presses **Continue**, also after a restart.
  What you do yourself still works. The status for access keys and `status.json` say it too.
  Approve all, trying your own tag and sorting the old tags have a Stop button too. It says what was done and what was not.
- **Ingredients under the steps:** with clearer steps, each ingredient gets a link to the step where it goes in, so Mealie shows
  it there and its amount changes with the servings. The AI proposes, plain rules decide, and only what is certain is linked; the
  Waiting page shows the links first. Links that are there stay. `CLEANUP_LINKS` (on) switches it off.
  A step like "add the dry ingredients" no longer stops all links of a recipe, only those of ingredients it can really be about.
  A test of clearer steps says so when there can be no links because the ingredient lines are only text.
- **What's missing:** a page, linked on Home, that lists the recipes without servings, a photo or a category, and those with
  ingredient lines that are only text, with a link to each one in Mealie. Mealie is read when you
  press "Look now"; the next look only reads the recipes that were changed. When a recipe without servings says them in its own
  words ("Serves 4 to 6"), a button fills them in, with undo.
- **New foods:** a page, linked on Home, with the foods and units that came into Mealie since a day you choose, so junk is seen early. For a
  food that Companion made it says for which recipe. "Fine, don't show again" puts one away. It changes nothing in Mealie.
- **No junk foods:** with `CREATE_FOODS` on, a name that looks like a piece of a line ("2 cups flour", "butter, melted", "salt to taste") does not
  become a food in Mealie. Its amount and unit are filled in, the name stays in the note, and the dry run says why. There is a limit too, under Advanced
  options: 20 new foods from one recipe (`NEW_FOODS_PER_RECIPE`) and 100 in 24 hours (`NEW_FOODS_PER_DAY`). Names such as "hot sauce", "crushed
  tomatoes" and "bay leaves", which Companion did not add before, now are.
- **Author and source:** Mealie does not keep who wrote a recipe. On the new page From the recipe's page you look it up for one recipe: Mealie
  reads the recipe's web page once more, Companion shows the author, links, email address and site published there, and a button keeps
  exactly that with the recipe (in its extra fields, which Mealie does not show to readers), with undo. `KEEP_AUTHOR` (off unless you
  switch it on) does it for each new recipe, once. Nothing is guessed.
  Some pages keep the author's name where Mealie does not pass it on. Companion no longer says that such a page names no author: when you
  press the button, it reads that page once itself to find the name. `KEEP_AUTHOR` never does that.
  After an update the page says when a look was made with an earlier version, so you know that "Look again" may find more.
- **Nutrition and more from the recipe's page:** the same look also shows nutrition, serving size, cuisine and diet that the page
  publishes and Mealie does not have yet. You tick what to add, and it is added in one change, with undo. Only clear numbers are used,
  nothing that is there is replaced, and a new tag is only made when you tick it.
- **Missing photo:** for a recipe without a photo, "Look up the photo" on What's missing finds the one that the recipe's own web page
  publishes, in the largest size it lists. You see it on that site first; a button then has Mealie fetch it, with undo. A photo that is there is never replaced or
  removed.
- **One recipe for real on two more pages:** while the dry run is on, Missing photo and From the recipe's page have "Do this one for real" too.
  A question first shows exactly what is written to that one recipe. The dry run stays on for all others, and undo works.
- **Clearer steps for one recipe for real:** while the dry run is on, clearer steps on the Waiting page have "Do this one for real". The
  question shows the old and new steps, the new ingredient links and what comes after it. Exactly that is written, or nothing.
- When adding what a recipe's page says goes wrong after a new tag was made, Companion names the tag that is in Mealie now, or may be. A
  recipe that its owner locked is refused before that.
- **Source links:** a page, linked on Home and on What's missing, that lists the recipes whose web page is gone, with a link to the recipe in
  Mealie and the address. It only looks when you press the button, with progress and Stop, and changes nothing in Mealie. Gone means "not
  found" or a site that does not exist any more, twice, some time apart; what Companion can't tell is listed apart. Companion visits these
  sites itself (Mealie can't tell whether a page is gone), only public addresses, one at a time, and sends nothing about you or your recipes.
- **Same recipes:** a page, linked on Home and on What's missing, that lists the recipes you may have twice: the same web address, the same or
  nearly the same name, or almost the same ingredients and amounts, with the reason and a link to both in Mealie. When a food is only in one of
  the two, such as beef in one and turkey in the other, the pair is "Less likely" and the food is named (the same name and only something extra in one: still
  "Likely"). It only looks when you press the button, also sees foods that were merged or renamed since, and changes nothing in Mealie. "Not the same" puts a pair away.
- **Names in capitals and odd names:** with `TITLE_TIDY` (off unless you switch it on), "GRANDMA'S BEST BBQ RIBS!!!" becomes "Grandma's
  Best BBQ Ribs!". Also names without any capitals, doubled spaces, codes like `&amp;` and loose dashes. Plain rules, no AI; what is not
  clearly odd or not certain stays. It goes with the words you take out in one suggestion, waits for your OK in the same way, and
  can be undone.
- Approve only some of a suggestion: single changes of clearer steps, single step names, and on "Do this one for real?" single
  ingredient lines can be switched off first. That part of the recipe stays word for word as it is. Steps that were split, joined or
  moved together, or that got something from each other, are one change. (Clearer steps that were already waiting before this
  version are still approved as a whole; "Suggest again" makes ones with the switches.)
- **Leave as is** on the Waiting page: puts away everything that waits for a recipe, and Companion asks nothing more about it and
  changes nothing by itself until someone changes the recipe in Mealie. New ingredients are still read. The recipes are
  listed at the bottom of the page, with **Ask again**.
- **Easy to follow copies (experimental):** the AI cuts each step of a recipe into single actions, and Companion checks
  every amount, time and temperature step by step. You approve it, then Mealie gets a second copy with its own tag and
  cookbook; the original is not changed. On the new page Easy to follow (one recipe, or older ones 10 at a time), for
  new recipes, or with `easy suggest`. Undo removes a copy that nobody edited. `EASY` is off unless you switch it on.
  A step that happens at the same time says what with. For new recipes the version is made last, and it is made again
  if Companion itself changes the steps while it waits. A step the AI can't get right keeps the recipe's own words, and
  the card says so. The style ADHD Friendly uses as few words as possible, and keeps the ones that say how
  soon ("right away", "quickly", "as soon as"). Only for recipes in English for now.
- **Edits to a recipe or its easy copy** (experimental; `EASY_SYNC`, default `ask`): when ingredients, the order of the
  steps, times, temperatures or a warning change in one of the two, the same change for the other one waits on the Waiting page.
  Each change is on its own, with its own card, message, answer and undo; steps added, removed or moved are one change.
  A changed value is put into the copy's own step, so your wording there stays; the AI is asked only when it has no clear place.
  An amount in two sizes, "2 pounds (905 g)", goes over as a whole; when only one of the two was changed, a person
  decides. When the same thing was changed in both, you pick which one goes over. `auto`
  (`EASY_SYNC_WHERE` says where: `both` unless you change it, so your original too) writes by itself only with a Mealie backup from the last 24 hours, and asks when it is
  not certain what goes over or a warning changed. Also `easy sync`.
  The status for access keys has `waiting_easy_sync`.
- **Mealie at a new address:** Companion knows its Mealie by an id, not by the address. The same Mealie at a new
  address keeps everything. If it looks like another one, Companion asks first ("the same" or "another"), and writes
  nothing until you answer: on the Connect page, on Home, or with `companion server`. "Another" moves what belongs to
  the old one to `old-servers/` in the data folder; nothing is deleted, and settings that would change its older recipes
  without asking are switched off. Give Mealie a static local IP, or a name that
  always points to it.
- **Title clean-up:** words you list in `TITLE_REMOVE_WORDS` (such as "Recipe" or "Easy") come off the names of new
  recipes, by plain rules and without AI. A new name waits for your OK on the Waiting page (`TITLE_APPLY=auto` changes it
  by itself; undo works), and `titles check` / `titles apply <slug>` also work for older recipes. Mealie makes a new web
  address from a new name, so old links to that recipe stop working. Off until you list words. The status for access
  keys has `waiting_titles`.
- **Step names:** the AI can suggest a short name for each step ("Bake"), which Mealie shows instead of "Step: 8", and
  section titles ("Dough") for longer recipes. You approve them on the Waiting page or with `names apply`; undo works and
  the step text never changes. `STEP_NAMES` is `off` unless you switch it on; `STEP_SECTIONS` adds the titles. The
  status for access keys has `waiting_names`.
- **Backups of Mealie on a schedule** (`MEALIE_BACKUP`: off, daily or weekly; `MEALIE_BACKUP_TIME`, `MEALIE_BACKUP_KEEP`).
  Companion's Mealie user must be an admin. Only scheduled backups Companion made are ever deleted; ones by hand stay and can have a label. **Settings, Backup** has a
  button "Back up Mealie now"; also `mealie-backup now` and `mealie-backup list`. Off by default.

### Added (safer first use)
- **Older recipes, 10 at a time:** a page for the recipes from before Companion's first start, linked on Home and on the Dry run
  page. In a dry run the 10 go on the Dry run list; otherwise you see the names, say yes, and they are done the same way as
  new recipes, each with its own undo. The service itself still leaves older recipes alone,
  but for one thing: when you change an amount, it corrects the bracket it wrote behind it, also after `measure <slug>`.
- **A backup of Mealie before a big run:** when you turn the dry run off, or switch on older recipes while it is off, the
  question says when Companion last made a backup of Mealie and has a button to make one. You can always go on without it, and nothing starts by
  itself after the backup. Switching on older recipes with the dry run off now asks first.
- **Dry run page:** each new recipe line by line, what it is and what it would become, and which new foods Mealie would
  get. "Do this one for real" writes only that recipe while the dry run stays on (also `process <slug> --for-real`).
  The question "Turn the dry run off?" says how many recipes come next, which ones, and which new foods.
- **Put back:** takes back the last undo (`undo <slug> --back`), also the edits a forced undo overwrote.
- The history says which lines need a look, and why.
- **Remember me** on the sign-in page: stay signed in for up to 30 days, also after a restart (`REMEMBER_DAYS`, 0 = off).
  Your Mealie sign-in is kept encrypted, with a key that is only in your browser's cookie. "Sign out on every device" is
  in the menu when another device remembers you. The README says what is kept and which risks stay. New package: `cryptography`.
- **Version page** (under Settings): which build you run, whether it is the latest for your image, the release notes, and
  what a newer one would bring. Home has a line when there is a newer one. Companion asks GitHub twice a day, without
  anything about you or your recipes; `UPDATE_CHECK=false` turns that off. The status for access keys has `build`,
  `build_date` and `update_available`.
- **Step times:** when a step of a new recipe says how long it takes ("Bake for 25 to 30 minutes"), Companion fills in Mealie's own field for
  it: 25 minutes, the lower number, as Mealie does. Plain rules, no AI; where it is not certain there is none, and a time that is
  there stays. Only for recipes in English. `STEP_TIMES`, off unless you switch it on.
- **The other measurements in brackets:** 350°F (175°C), 9x13-inch (23x33 cm), 500 g (1.1 lb). For new recipes, in the
  steps, small under each ingredient and/or in one note; each has its own switch, and all are off (`MEASURE_STEPS`,
  `MEASURE_LINES`, `MEASURE_NOTE`, `MEASURE_ADD`). It works both ways, metric to US too. Companion does the math, not the
  AI. Undo works, the dry run shows it, and `measure <slug>` does an older recipe.
- **No bracket where Mealie converts the ingredient itself:** Mealie's own unit switch changes the amount and unit of a line, but not
  its note, so `(480 ml)` was there twice. `MEASURE_LINES` now skips ingredients whose unit has a standard value in Mealie. Those
  are nearly all common units, so it adds much less than before; `MEASURE_LINES_ALWAYS=true` (Advanced options) puts it
  under every ingredient again. Steps and the note under the recipe did not change, and brackets that are there stay and still follow
  your edits.
- **Smaller and bigger units in the same bracket:** 1.4 kg (1400 g), 32 oz (2 lb), or with the other system
  2 lb (32 oz / 905 g). `MEASURE_OTHER` (on), `MEASURE_SMALLER` and `MEASURE_BIGGER` (off) are separate switches, for metric and
  US, and `MEASURE_WEIGHTS`, `MEASURE_VOLUMES`, `MEASURE_TEMPERATURES` and `MEASURE_LENGTHS` say which measurements it is for.
  Without the new switches everything stays as it was. Recipes that are done are not changed.
- **A bracket of Companion's own follows your edit:** change `350°F (175°C)` to `375°F (175°C)`, and Companion makes it
  `375°F (190°C)`, in steps, ingredients, the note and an easy copy. Before, it stayed wrong, and with an easy copy you had to
  correct it by hand. Brackets of the recipe's writer, or ones you changed, are never touched. Undo leaves your edit in place.
- **No second bracket next to the writer's own:** `1 cup (8 oz) butter` becomes `1 cup (8 oz / 225 g) butter`, no longer
  `1 cup (240 ml) (8 oz / 225 g) butter`. Where it is not sure that the two are the same amount, nothing is added.
- Your Mealie profile picture is in the menu, and everyone's is in the People list. Without a picture you see the first
  letter of the name, as before.
- Home shows recipes that were skipped, and recipes the AI gave no usable answer for, each with the reason.
- A warning when `CREATE_FOODS` is on but Companion's user may not add foods in Mealie.
- README: how to set up a PC that runs the AI (sleep, Wake-on-LAN, a fixed address).
- **A program of your own can say that the AI is paused** (`POST /api/v1/ai`), with a reason such as overloaded, being
  updated or its computer being used for something else, and a note in its own words. Home shows it calmly, and no alerts are sent. The pause ends by itself unless it is renewed, and "back" makes
  Companion try the AI at once. Needs an access key with "Say that the AI is paused" on. The README says how.
### Changed (easier to use)
- Clearer steps: an amount that the AI copied from the ingredient list into a step was a warning. Now that step stays as it was,
  and the rest of the suggestion goes on. (Suggestions that were already waiting keep the warning.)
- **The top box on Home says what the color means.** Green is "All good". Orange is something for you: "Needs your OK" or
  "Needs a look". Red is something that does not work, and it says what, such as "The AI is not answering".
  Each has its own icon, so it does not depend on the color alone. The Mealie, AI and Notifications boxes open their
  settings, and the AI model is only shown there. After a restart the AI says "Not checked yet" until the first check.
- The sign-in page is calmer: the name and password stand out, and tick boxes have the same look as the fields.
- **Amounts are shown as fractions**, such as 1/4 and 1 1/3 instead of 0.25 and 1.333, on every page and in the
  commands. What is stored in Mealie does not change. Units with fractions off in Mealie keep decimals.
- **Settings in plain words:** every choice has a clear name and a line that says what it does, instead of values such as
  `nlp` or `wait-then-continue`. Those stay the same in Docker and the files. Numbers show their unit.
- The settings start with **General** (was Running), where the dry run is. Parsing is now called Ingredients, and Clean-up
  is called Clearer steps. Settings few people need moved to "Advanced options".
- The Dry run page says what to do, step by step, and is in the menu while the dry run is on.
- The settings are in three parts: Recipes, Connections, and Access and safety. Web page is now called Sign-in, and
  "Approve many at once" moved from there to General (still only for Mealie admins).
- Tags: Options has a part for new recipes and one for tags already in Mealie. Custom tags is now called Your own tags,
  and Existing tags is called Tidy old tags.
- Less text on Waiting, History and People.
- A calmer look, closer to Mealie: a nearly white background, white cards and flat orange. The sign-in box is in the
  middle of the window on a computer.
### Changed (safer first use)
- **`DRY_RUN` is now on when it is missing or empty.** Set `DRY_RUN=false` to let Companion write.
- A line is only linked when every number and word of it is kept. "2 cups + 2 tablespoons sugar", or a line that would
  lose a word, stays as text for review. "teas." and "tbls." are understood.
- A step suggestion that drops a "not" or swaps times or temperatures is thrown away; swapped foods are a warning.
- A suggestion made in a dry run stays valid after the real parse if it still fits. One that is out of date says so at once.
- An AI answer that was cut off is asked once more, with more room and without "thinking".
- An undo names the new foods that stay in Mealie.
- The image uses fixed versions of Python and its libraries.
### Fixed (safer first use)
- Ingredients under the steps: a later step such as "Pour 1/3 cup (80 ml) of batter per waffle" no longer takes away the links of the step where
  the ingredients go in. That is an amount of the batter, not of an ingredient.
- The checks of clearer steps read "2 and 1/2 cups", "2-1/2", "an hour and a half" and "1h 30m" as one amount. Before, a new text could say
  1/2 cup or 1 hour, and it passed. What can't be read for certain may not change.
- The checks also refuse a new text that lost "per waffle", "on each side" or "every 10 minutes" next to an amount or a time.
- A right suggestion is no longer refused for "1 inch" in the place of "1-inch", or for a temperature that is only in a step's summary: the
  summary stays with its step. The test of clearer steps shows the summaries.
- "Why some tags were left out" says the limit in plain words, not the name of the setting. Also on cards that were saved by an earlier version.
- After "Check" on the Backup page it says at once that the backup is being checked, not that one is being made.
- The Version page shows each heading of a version once.
- Steps that were joined keep the links to all their notes (before: only the first one), and in an Easy to follow copy a
  step's note link goes to the copy's own note.
- A fraction sign right after a number ("1½ cups") was read as 11/2 by the checks.
- "1/2 hour" was read as 2 hours.
- After several undos, a later undo could make Companion forget an earlier one and do that work again.
- Measurements added by Companion no longer make waiting step names or an Easy to follow version outdated.
- An amount with a second size that does not match, "3 pounds (905 g)", gets no third one. Companion updates only a bracket it wrote
  itself; for any other it says that the two do not match.
- The other measurements no longer add a size that is there already, as in "1 pound (16 ounces, 455 g)", "1 cup (2 sticks / 226 g)" and
  "8-ounce packages (225 g each)"; "1 pound (16 ounces)" gets it once; and 1 g gets no "(0 oz)".
- Running `measure` twice could take away the note under the recipe when an ingredient's own words had a size, "14 oz each".
- What waits for a recipe that you deleted in Mealie goes off the Waiting list by itself, after Mealie said twice that
  the recipe is gone. When Mealie does not answer, everything stays.
- The Dry run page no longer says that nothing was changed in Mealie right after you did a recipe for real.
- "Do this one for real" says before you press Yes that the other measurements come later, when new steps for that recipe
  still wait for your OK.
- Easy to follow no longer makes a step of the second half of a sign that something is done ("Remain soft in the center.").
- When "Back up Mealie now" fails before it starts, the Backup page still says why after you load it again.
- **New recipes are now picked up on a real Mealie.** It writes the same time in two ways, so Companion took every new
  recipe for one that was still being edited and waited forever. Commands for one recipe were not affected.
- A save that got no answer is no longer sent again over an edit made in the meantime.
- Amounts such as 1/3 are rounded as Mealie stores them, so the check after a save no longer stops writing.
- The review tag is looked up before new foods are made, so a refused tag leaves no foods behind.
### Added
- Watches Mealie for new recipes and parses their ingredients with Mealie's own parser
  (`nlp`, `brute` or Mealie's AI parser).
- `Needs review` tag for low-confidence results; undo for every change; dry-run mode.
- Health check, status file and optional alerts (ntfy, webhooks, Apprise).
- Commands: `status`, `dry-run`, `process`, `undo`, `eval parse`, `set-cutoff`, `resume`.
- Container image built by GitHub Actions: `ghcr.io/tinkerhound/mealie-companion`.
- Unraid template.
- Optional AI settings (`AI_BASE_URL`, `AI_MODEL`, `AI_API_KEY`, `AI_TIMEOUT_SECONDS`) for
  an OpenAI-compatible server such as a local Ollama. AI off when they are empty. `status`
  shows whether the AI can be reached.
- Step clean-up (beta, needs the AI): `suggest`, `show`, `apply`, `reject` and
  `eval cleanup`. The AI suggests clearer steps; a suggestion that invents or changes an
  amount, time or temperature, drops an ingredient, makes a food-safety claim, or can't
  keep step titles, links and timers is thrown away. Nothing changes until `apply`, and
  `undo` reverts it. Amounts the AI copies from the ingredient
  list into a step are allowed but shown under "Check before approving", because step text
  does not scale when you change the servings.
- `CLEANUP=true` makes the service ask the AI for a clean-up suggestion on each new recipe
  after parsing it. It only saves the suggestion: you still `apply` or `reject` it.
- When the AI does not answer, parsing goes on and only the AI work waits:
  `AI_UNAVAILABLE` (`wait-then-continue`, `wait` or `continue`), `AI_WAIT_HOURS` (6) and
  `AI_CATCH_UP` (true). Waiting recipes are kept across restarts. One alert when a recipe
  has waited 30 minutes, one when the AI is back. The AI never makes the container
  unhealthy. `status` shows the AI stage, waiting recipes and suggestions.
- `AI_TAG` (default `AI enhanced`, empty = off): added when an AI change is written to a
  recipe (an applied clean-up). `undo` removes it.
- `status` shows whether DRY_RUN is on.
- Notification levels: `NOTIFY_LEVEL` (`problems`, `warnings` default, `review`,
  `activity`), a switch per event (`NOTIFY_VERSION`, `NOTIFY_SKIPPED`, `NOTIFY_AI`,
  `NOTIFY_REVIEW`, `NOTIFY_SUGGESTION`, `NOTIFY_PROCESSED`, `NOTIFY_FOODS`: auto, on or
  off), `NOTIFY_GROUPING` (per check or per recipe) and an optional daily summary
  (`NOTIFY_SUMMARY`, `NOTIFY_SUMMARY_TIME`). Errors are always sent.
- `test-notify` command: sends one test message to `NOTIFY_URL`.
- AI tags, first part (needs the AI): `tags.yml` in the data folder holds the tag word
  list and every AI tags option, with comments; `never:` lists names the AI must not use.
  `tags sort` sorts the tags already in Mealie into keep, merge and remove as a proposal in
  `tags.yml` (changes nothing in Mealie); `tags sort --again` after a review. `status`
  shows whether `tags.yml` reads correctly. Tagging new recipes comes in a later beta.
- AI tags (`AI_TAGS=true`, needs the AI): each new recipe gets a category (the course) and
  tags from the word list in `tags.yml`, checked (list only, limits, `one_of`, `never`,
  nothing twice) and written in one change with the `AI enhanced` tag; `undo` takes them
  off. In a dry run or with `write: suggest`, saved as a suggestion: `tags suggest`,
  `tags show`, `tags apply`, `tags reject`. New names wait on a list (`new_names: approve`),
  or are created with `auto` (daily cap). Runs before the step clean-up when both are on.
  Unraid template: `AI_TAGS` field.
- `tags approve [name]` lists waiting new names or approves one (added to `tags.yml` and to
  the recipes that wanted it, undo works); `tags reject <name>` puts it on the never list.
- `tags sort` also sorts the categories already in Mealie: merge into a course, become a
  tag (with the course its recipes get), keep as a new course, or remove.
- `tags.yml`: a `drink` tag group (Alcoholic, Alcohol Optional, Cocktail, Mocktail, Craft
  Soda), `separate:` (names never merged into each other, such as Cocktail and Drink),
  `one_of:` (at most one per recipe, such as Alcoholic / Alcohol Free / Alcohol Optional)
  and `meanings:` (short meanings the AI reads). An existing `tags.yml` gets the new drink
  names once, skipping names you already have or put in `never:`.
- Tag clean-up (`TAG_CLEANUP`: `approve` default, `recipes`, `auto`, `off`), once the sorting
  in `tags.yml` is reviewed: junk and duplicate tags come off each new recipe, old categories
  become the right course or a tag, and a tag named like a course becomes the category.
  `undo` works. `tags tidy` shows the same for recipes you already have, `tags tidy --apply`
  does it; `existing_recipes:` in `tags.yml` can make that automatic or turn it off.
- Tags left on no recipe wait for your OK: `tags approve --deletes`, `tags approve <name>`, or
  `tags reject <name>` to keep one. `undo` makes a deleted tag again when a recipe needs it.
- `NOTIFY_TAGS`: a message when new or unused tags wait for you, or were deleted (`review`
  level). `status` and the daily summary count them too.
- `waiting` command: everything that needs your OK in one list, with the command to say yes
  or no to each.
- `history` command: what Companion changed, newest first, for all recipes or one
  (`history <slug>`, `--limit`), with the tags put on or taken off and the `undo` command.
- Diet tags (Gluten Free, Dairy Free, Vegetarian, Vegan, Alcohol Free) are checked against the
  ingredients and steps: one that doesn't fit, or might not, is left off, also when an
  ingredient has a word Companion doesn't know. Other "... Free" tags are never added by the AI.
- `Make Ahead` only when the recipe's text supports it, `Weeknight` only on a Main, Soup or
  Salad, `Brunch` only on a Breakfast or when the recipe says brunch, and `Cocktail`,
  `Alcoholic` and `Mocktail` only when the ingredients agree.
- `eval tags` command: shows which categories and tags the AI would give your recipes (the
  newest 30, or a list file) and writes a report. Saves and changes nothing.
- Tags about time: new `Quick Prep` (little work, then it waits by itself, such as overnight
  oats) and `Overnight`. The AI estimates the times, they are checked against the recipe's
  steps, and `Quick`, `Quick Prep` and `Overnight` follow from them; `Easy` and `Weeknight` are
  taken back when the recipe is too much work or too long. Limits in `tags.yml`:
  `quick_minutes`, `quick_prep_minutes`, `easy_minutes`, `easy_ingredients`,
  `weeknight_minutes`. An existing `tags.yml` gets the new names and meanings by itself.
- Settings files: at the first start the Docker values, the token included, are copied to
  `settings.yml` and `secrets.yml` (mode 0600) in the data folder. Changes there are used at the
  next check, without a restart; a value that isn't valid is refused and the old settings stay.
- Web page (beta, port 9926), first part:
  - First-start setup: type the code from the log, give Mealie's address and sign in once as
    Companion's user. Companion makes its own API token. `MEALIE_URL` and `MEALIE_TOKEN` are no
    longer required; without them the container waits for the setup instead of restarting.
  - Sign in with your Mealie account. After 3 wrong passwords a name or
    visitor waits 15 minutes (`SIGNIN_TRIES`, `SIGNIN_WAIT_MINUTES`), and Companion stays below the
    5 at which Mealie locks an account. `NOTIFY_SIGNIN`: a message about it (`warnings` level).
  - Home: the state of Companion, Mealie and the AI, what is waiting, and the latest changes
    (each tag and category a change added or removed is a green or red bubble), and how many things need your OK.
    The edge of the top box glows green, amber or red with the state. "Connect again" when Mealie no longer
    accepts the token.
  - Settings: every option of `settings.yml` in groups, with a short explanation. Mistakes are shown at the
    field and save nothing; keys and tokens can be replaced but are never shown; turning the dry run off asks first.
    The Mealie address can be changed by connecting again.
    What most people need is always in view; the rest is in a closed box "Advanced options".
  - Tags: the tag options, the tag list (switch tags off), custom tags, and the check of how the AI sorted the
    tags already in Mealie, which can be started there too.
  - History: everything Companion changed, with filters, a search, the steps and ingredients before and after, and Undo
    (also on Home). Undo asks first, undoes only the change you clicked, and asks once more if someone edited the recipe since.
  - People: everyone in your Mealie group can sign in, and you decide what they can do. Groups (No access, Look only,
    Family, or your own) hold the permissions; one person can differ from the group. New people have no access until
    you give it, unless you choose another group for them to start in. Mealie admins can always do everything.
  - History, also the `history` command, says who made each change.
  - The menu has small headings (Recipes, Set up). On a phone the bar has Home, Waiting and More.
  - Waiting: everything that needs your OK, in full, with Approve and Reject, and its number in the menu. Choose which tags
    to add and which recipes get a new name; "Suggest again" asks the AI once more, for example after you edited the recipe.
    Unused tags can be deleted all at once (`APPROVE_ALL`: off, unused-tags or everything).
  - Custom tags: explain in your own words when a tag fits. The AI adds it, asks first, or leaves it to you
    (`ask_first` and `by_hand` in `tags.yml`). "Try it" shows which recent recipes would get it. A tag about a diet or
    an allergy that Companion can't check (Nut Free, Keto) always waits for your OK, however it got on the list.
    "Not desserts" in the explanation always wins: the tag then never goes on a dessert.
  - Links to Mealie: its public address, its home address, or by where you are (`MEALIE_LINK_USE`).
  - A side menu with your name at the bottom: light, dark or automatic colours (kept per browser) and Sign out.
  - The highlight in the menu glides to the page you open.
  - Small, quick animations for menus, buttons and page changes; none if your device asks for less motion.
  - The license, a link to the source code and "no warranty" at the bottom of every page.
  - For a reverse proxy: `PUBLIC_ADDRESS` and `TRUSTED_PROXY`. `WEB_PORT` (Docker) changes the port or turns the page off.
  - Unraid template: the port and a WebUI entry.
- "My notifications" on the web page, in the menu under your name: everyone with access gets messages
  on their own phone (ntfy, Discord, Telegram and others), with their own choice of events, only their
  own recipes, one message per recipe, quiet hours and a daily summary. People only hear about what
  they may do; problems come with details only for who can fix them. New settings: `NOTIFY_PEOPLE` and
  `NOTIFY_SERVERS`. Admins see on the People page who gets messages, and can remove an address.
- `NOTIFY_TAGS` also tells you when tags for a recipe wait for your OK.
- `LEAVE_ALONE_TAG`: recipes with this tag in Mealie are never changed. Only Undo still works on them.
- `CLEANUP_LEVEL`: how much the AI may change steps (`light`, `normal`, `thorough`).
- `CLEANUP_AUTO` (off by default): put clearer steps on a recipe without asking, when there is nothing to check.
- Backup: settings, tag list, people and their choices in one file, without secrets. On the web page (Settings,
  Backup) and with the commands `backup` and `restore`. Restoring shows first what would change.
- Access keys (Settings, Access keys): let a home dashboard, Home Assistant or a script read the status, the
  settings without secrets, what is waiting and the history, as JSON under `/api/v1/`. Off until an admin makes a key.
  Advanced options per key, each off by default: check for recipes now, ask for suggestions, run tests, and use from
  outside your home. No key can approve, undo or change settings.
- History also shows changes to settings, the tag list and people, with who made them. Everyone only sees what
  they may change themselves.
- `UNDO_DAYS` (30): how long a change can be undone. The change itself stays in the history.

### Fixed (dev)
- AI errors are said as they are. When the AI server answers with an error, the page (and the
  access-key job) now shows its own message, for example "The AI server answered with an error
  (HTTP 500): error starting llama-server: llama-server binary not found", instead of "The AI does
  not answer". With no message from the server, a plain default per error code is shown (not ready
  yet, too many requests, model not found, key refused, a problem of its own). When there is no
  answer at all, the reason is given (cannot connect, no answer within N s). An unusable AI answer
  now says why too (cut off, not JSON, wrong shape).
- AI tags: recipe times are checked better. The times in the steps are now added up (before, only
  the longest one counted), with the work that isn't a timed step on top; steps done "meanwhile" and
  a head start ("30 minutes before baking") don't add up. An AI total at least twice everything the
  steps allow is brought down, but only when every wait in the recipe has a time. After an overnight
  or slow-cooker wait, the evening is the steps that follow it. So a 30 + 15 minute soup with 10
  minutes of work no longer gets `Weeknight`, and muffins are no longer timed at 4 hours.
- `eval parse` no longer stops at a recipe that has the `LEAVE_ALONE_TAG`: it says so and goes on.
- Approving the tags of a recipe no longer makes its waiting step suggestion out of date, and the other way around.

### Changed (dev)
- Undo data older than 30 days is thrown away from now on. Set `UNDO_DAYS` to 0 to keep it forever.
- Home is no longer green while something waits for your OK, and says how many things do.
- The menu highlight and page changes are quicker.
- Waiting: the words that were not in the recipe are folded away behind their number.
- **Docker values are ignored once `settings.yml` exists**, except `PUID`, `PGID`, `TZ` and the
  data folder. The log lists the ones you can remove and warns when one differs from the file.
- AI tags: a second category only when the recipe says it is served both ways; seasons, holidays
  and occasions only when the recipe points to one.
- A name the AI picked and also asked for as new is no longer listed as left out.
- New, simpler icon: the chef robot alone, with the Mealie logo on its hat.
### Fixed (dev)
- An edit of `tags.yml` made while the AI was busy is no longer overwritten when Companion adds a
  new name or finishes `tags sort`. Changes to `tags.yml` and the waiting list use a lock.
- An "AI waiting" or "AI is back" alert that failed to send is tried again instead of
  being lost.
- `AI_DURING_DRY_RUN` (default true): with `DRY_RUN=true` the service still saves clean-up
  suggestions; false = no AI work during a dry run.
- `RANGES` setting for amounts like "4-5 cups": keep as text (default), or use the low,
  middle (rounded or exact) or high amount, with the original range kept in the note and
  the recipe tagged for review.
### Fixed
- A suggestion for clearer steps now gets the “Outdated” mark on the Waiting page after its recipe was edited in Mealie, also for older recipes and during a dry run (for an older recipe within about an hour).
- Clean-up checks now read numbers that touch letters ("375F", "9x13"), so a rewritten
  temperature is no longer rejected and a changed pan size is caught.
- "warm water", "dried oregano" and "ripe bananas" now link to the foods water, oregano and banana,
  with the other word in the note. With `CREATE_FOODS=true` a missing food is made with the plain
  name ("oregano"). Names where the word makes it another product ("hot sauce", "dry mustard",
  "dried cranberries") are not shortened: no link to the shorter name, and no new food.
- "basil leaves" links to an existing food "basil" (the part word goes to the note), and
  "bay leaves" matches "bay leaf". No new food is created with leaf, sprig, bud, stalk or
  stem in its name.
- The `eval` report shows already-parsed lines in full ("1 Bag Oreo Cookies (16 ounces)"),
  not only their note.
- The check after each save no longer stops writing because Mealie gave the recipe's steps
  new ids (Mealie does this on every save). Step text, titles, times and ingredient links
  are still checked.
- The report says why a recipe gets the review tag: lines left as text, an amount chosen
  from a range, or both.
