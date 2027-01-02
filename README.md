<p align="center"><img src="assets/icon.png" width="160" alt="Mealie Companion icon"></p>

# Mealie Companion

A small helper container for [Mealie](https://github.com/mealie-recipes/mealie), the
self-hosted recipe manager. It watches for newly added recipes and parses their
ingredients automatically using Mealie's own ingredient parser, so you don't have to do it
by hand. Recipes it isn't sure about get a **Needs review** tag instead of a guess.

> **Status: early beta.** Under active testing; not ready for everyday use yet. The `dev`
> branch is the beta track.
>
> This is an independent community project, not made or endorsed by the Mealie team.

## What it does
- Checks Mealie for new recipes on a timer and parses their ingredients
  (`nlp`, `brute` or Mealie's AI parser).
- Tags low-confidence results with **Needs review**, and says on the History page which lines to look at.
- Leaves a line as text when part of it would get lost: every number and every word of the line has to end up in the
  amount, the unit, the food or the note.
- Keeps a copy of each recipe before changing it, so changes can be undone.
- Health check, optional alerts (ntfy, webhooks or any Apprise URL), and a dry-run mode.
- A web page for setup and a look at what Companion is doing (beta).

## Quick start
1. In Mealie, create a user for Companion with no extra permissions (only for
   [backups of Mealie](#backups-of-mealie) does it have to be an admin), and a tag called
   `Needs review`. (Only if Companion should add missing foods (`CREATE_FOODS`) or make tags itself, turn on
   "User can manage group data" for that user. Then it makes the review tag too.)
2. Put [`compose.yaml`](compose.yaml) in an empty folder and start it there. Nothing has to be filled in:
   ```bash
   docker compose up -d
   ```
3. Open `http://<your server>:9926` and type the setup code from the log
   (`docker logs mealie-companion`).
4. Fill in Mealie's address and sign in with the Companion user. Companion makes its own API
   token and forgets the password. Then sign in with your own Mealie admin account.

Companion starts in a dry run: nothing is written to Mealie until you turn it off (Settings, General, or
`DRY_RUN: false` in `settings.yml`). Without a `DRY_RUN` setting it counts as on. See [Dry run](#dry-run-look-first).
All settings are on the web page. To set Companion up without it, see [`env.example`](env.example).

**Unraid:** download the template, then pick it under Docker > Add Container:
```bash
curl -o /boot/config/plugins/dockerMan/templates-user/my-mealie-companion.xml https://raw.githubusercontent.com/tinkerhound/Mealie-Companion/dev/unraid/mealie-companion.xml
```
The template asks only for the port, the data folder and the user that owns it. Everything else is on Companion's web page.
Do step 1 above first. After **Apply**, go on with steps 3 and 4: **WebUI** in the menu of the container's icon opens the page, and **Logs** there shows
the setup code. The container is called `Mealie-Companion` there, so use that name in the commands on this page. A Community Applications listing is planned.

**A newer version:** Companion never updates itself. With Compose, run `docker compose pull` and then `docker compose up -d` in its folder; on Unraid,
use **Check for Updates** on the Docker page. The data folder stays, with your settings and what can be undone. Keep a copy of it from before the
update: an older version can refuse settings that a newer one saved.

### Give Mealie a fixed address
Mealie needs a **static local IP address** (a DHCP reservation in your router is enough), or a name that always points
to it: a container name on the same Docker network (`http://mealie:9000`), or your own domain
(`https://mealie.example.com`). The machine Companion runs on needs the same for its own web address. When Mealie's
address changes, Companion can't find it until you change the address too: on the web page under **Settings, Mealie,
Connect again**, or where you set `MEALIE_URL`.

When you change it, Companion checks whether it is the same Mealie (by the id of its group, never by the address).

- **The same one:** nothing else changes. After a restore of Mealie's own backup on another machine it is also the same.
- **It looks like another one:** Companion asks, and changes nothing until you answer. **The same Mealie** (set up
  again, or another group) keeps the history, the waiting list and the list of backups it made. **Another Mealie**
  starts fresh: what belongs to the old one moves to `old-servers/` in the data folder (nothing is deleted), only
  recipes added from then on are new, and people get access again. Settings, the tag list and access keys stay, except
  that nothing changes the other Mealie's older recipes without asking: `BACKFILL` is switched off, `TAG_CLEANUP=auto`
  becomes `approve`, and `existing_recipes: auto` in the tag list becomes `command`. If the power or the disk fails
  half way, Companion finishes the move at its next check and changes nothing before that.

On the Connect page the question comes before anything is saved. If you changed the address by hand, Companion stops
writing and making or deleting backups, and asks on Home (admins), or run `companion server` in the container, then
`companion server same` or `companion server new`.

## Settings
At its first start, Companion copies the settings you gave Docker into two files in the data
folder. From then on it reads only those files:

| File | What is in it |
|---|---|
| `settings.yml` | every setting, with a short explanation and its default |
| `secrets.yml` | the Mealie token, `NOTIFY_URL`, `AI_API_KEY`, `AI_HELPER_URL` and `AI_HELPER_KEY`; readable only by Companion's user |
| `remembered.json` | sign-ins with "Remember me", encrypted; readable only by Companion's user. Deleting it is safe: after the next restart people sign in again |

- Edit them with any text editor. Changes are used at the next check, without a restart.
- A value that isn't valid is refused: the old settings stay, and the log (and an alert, if
  `NOTIFY_URL` is set) says what is wrong.
- **Changing these settings in Docker does nothing after the first start.** The log lists the
  Docker values you can remove, and warns when one differs from the file. Only `PUID`, `PGID`,
  `TZ`, `WEB_PORT` and the data folder stay Docker settings.
- To copy the Docker values again, stop the container, delete `settings.yml` and start it.
  Secrets already in `secrets.yml` are kept.
- `companion config` shows the settings in use, secrets hidden.

### Dry run: look first
While the dry run is on, Companion does all its work on new recipes but writes nothing.
- **Home, Look at them** (the page `/dry-run`) shows each recipe line by line: what it is now, what it would become, and
  which new foods Mealie would get.
- **Do this one for real** writes only that recipe; the dry run stays on for all others. Look at it in Mealie, and use
  Undo on the History page if it isn't right. This needs the permission to change settings.
  Under **Leave some lines as text** you can switch off single lines: they stay exactly as they are, and Companion does not read
  them again by itself. Other measurements then come later, once the dry run is off.
- The pages **Missing photo** and **From the recipe's page** have the same button for one recipe: add its photo, keep its author, or add the
  nutrition, serving size and tags you ticked. A question first names the recipe and shows exactly what is written. If the recipe or
  what was found changed since, nothing is written.
- On the **Waiting** page, **clearer steps** have it too, for one recipe at a time. The question shows the steps before and after, with the
  new ingredient links and without the changes you switched off, and what comes after it: a tag for AI steps, or other measurements and
  step times that waited for the steps (those come later, not in a dry run). This needs the permission to approve and the one
  to change settings. Tags, titles, step names, easy copies and "approve all" only show what would happen.
- Amounts are shown as fractions, such as 1/4 or 1 1/3. Mealie stores them as decimals (0.25, 1.333) and shows fractions
  too, unless "fraction" is off for that unit in Mealie. Then Companion shows the decimals as well.
- When you turn the dry run off, Companion says how many recipes it starts with, and which.
- An undo does not take new foods out of Mealie. Delete those in Mealie if you don't want them.

**Only some parts in a dry run:** with the dry run off, `DRY_RUN_PARTS` (Settings, General, Advanced options, “Keep in a dry run”) names the parts
that still only show what they would do: `ingredients`, `measurements`, `steps` (step names too), `titles`, `tags` (tidying and deleting unused ones
too), `easy` (easy copies and handing on changes) and `author` (what the recipe's page says). It can only make Companion do less: with `DRY_RUN` on, everything stays in the dry
run whatever is in here. For such a part all is as in the full dry run: Approve and the commands (they then say that `DRY_RUN` is on) only show what would
happen, “Do this one for real” works where the full dry run has it, and Undo always works. Good to know:
- While only the ingredients are in it, new recipes are not read for real, and their measurements wait. The AI's steps, titles and tags go on.
- Measurements in it show nothing while the ingredients are not: they wait, and are done when you take them out of the dry run. The page Older recipes leaves them out.
- Not on the list, because only a person starts them: photos, what is missing, merging foods, and undo. `AI_DURING_DRY_RUN` is only about the full dry run.
- Taking a part out asks if you are sure first.

### Older recipes, 10 at a time
Companion leaves recipes from before its first start alone. On the page **Older recipes** (linked on Home and on the Dry run
page; it needs the right to change settings) you can do them in groups of 10: the ingredients, the other measurements and step times, by
your settings, the same way as new recipes. It asks the AI nothing.

- **Dry run on:** the 10 go on the Dry run list, marked "Older", and nothing is changed in Mealie. Turning the dry run off does
  not change them either, and empties the list. (With "Include older recipes" on, the service does them like new ones.)
- **Dry run off:** you see the names first, with the offer of a backup of Mealie, and then say yes or cancel.
- Recipes that are done, left alone, left as they are, locked, just edited, or have nothing to do are passed over. One that was edited after you
  saw the question is not changed. It stops at the first recipe that Mealie did not save as sent.
- Each recipe has its own line in the History, with Undo.
- To let Companion do all of them by itself instead, switch on "Include older recipes".

### What's missing
The page **What's missing** (linked on Home; it needs the right to change settings) lists the recipes without servings, a
photo or a category, and those with ingredient lines that are only text, with a link to each one in Mealie. Looking changes
nothing and asks the AI nothing, so it also works in a dry run.

- **Servings:** when a recipe without servings says them in its own words, such as "Serves 4 to 6", the page shows those words with a button
  "Fill in 4 servings" (the lower number). Nothing is filled in without that button, and Undo on the History page takes it back. When the
  recipe says two different numbers there is no button. Only for recipes in English. While the dry run is on, the button is **Do this one for
  real**, with a question first.
- **Prep and cook time:** the same, for a recipe where Mealie's prep or cook time is empty and the recipe gives it as such: a line like "Prep time: 15
  minutes | Cook: 1 hour 10 minutes" in the description, a note, or a step with nothing else in it. Each time has its own button, and a time that
  is there is never changed. A step that says "Bake for 25 minutes" is not the recipe's cook time. There is no button for a range, "about", "overnight"
  or "plus chilling", when the recipe gives that time in two ways, when it is longer than the total time, or when it may be about something else
  (an air fryer version, or a part such as the sauce or the frosting). Recipes without a time that don't say it themselves are not listed: many need no cooking.
- **Photo:** for a recipe without a photo, **Look up the photo** has Mealie visit the recipe's source page once. When that page names a photo in
  its recipe data, you get a link to look at it there, and **Add this photo** has Mealie fetch exactly that picture. Companion downloads
  nothing from that site itself. One recipe at a time, and never over a photo that is there. Undo on the History page removes the photo, but only while it is still
  the one Companion added; that undo can't be taken back, but you can look the photo up again. When Mealie gives no answer, Companion
  does not try again by itself, and does not count a photo that turns up later as its own. While the dry run is on, the button is
  **Do this one for real**, with a question first.
- Mealie is only read when you press **Look now**, one recipe at a time. The first look at a large library takes a while, and
  you can stop it. After that only the recipes that were changed are read again. The result stays until the next look.
- A yield such as "12 cookies" counts as servings. Section titles, empty lines and links to another recipe don't count as text.
- Easy to follow copies are left out, because their original is on the list already. Recipes with your `LEAVE_ALONE_TAG`, or with
  "Leave as is", are on it like all others: Companion leaves those alone, but you may still want to know.

### New foods
The page **New foods** (linked on Home; it needs the right to change settings) lists the foods and units that came into Mealie since a day you
choose (at first the last 30 days), so you see it early when something odd came in, such as "2 cups flour" as a food. It only shows them, also
in a dry run: you rename, merge or delete them in Mealie.

- For a food that Companion made (`CREATE_FOODS`), it says for which recipe, with a link. Mealie says of the others when they were made, but not by
  whom or for which recipe. They came with an import, by hand or from Mealie's own starter list.
- "Fine, don't show again" puts one away in Companion only. The filter "Put away" shows those, with "Show again".

### Fill in the blanks (standard values and shop labels)
The page **Fill in the blanks** (linked on Home and What's missing; it needs the right to change settings) lists two details that are often empty in
Mealie, with a suggestion for each. Nothing is changed until you say yes to a question that shows all of it.

- **Units without a standard value.** Mealie gives a unit such as tablespoon its value (1/2 fluid ounce) only when the unit is made under a name it knows.
  Older units, and names such as "tbs" or "Cups", have none, and then Mealie can't convert them. Companion offers the value when the unit's own name
  is certain. "T" or "c" alone, and names that say two things, are listed with the reason. Once a unit has a value, Companion does not add the other
  amount to its ingredient lines any more, unless `MEASURE_LINES_ALWAYS` is on.
- **Foods without a shop label.** Mealie sorts the shopping list by these labels. Companion only chooses from the labels you made in Mealie and never makes one.
  For clear, common foods with an English name it uses plain rules. For the others you can press **Ask the AI**, or choose one yourself.
- **Only blanks are filled.** Companion reads each one again right before it saves it. One that is not empty any more, or has another name, is left as it is.
  Afterwards it compares the whole food or unit, and stops at once if anything else changed. Mealie has no lock for this: an edit that someone saves
  in the same split second can be lost.
- **Undo** is on the same page, for one or for all of a time (it needs the right to undo). It only empties what still has the value that Companion gave it.
- In a dry run you can look and ask the AI, but nothing is filled in or undone.

### Names of foods (one way of writing them)
The page **Names of foods** (linked on Home, Fill in the blanks and Foods that may be the same; it needs the right to change settings) lists the foods in Mealie that are not written
the way you chose with `FOOD_NAMES`, each with the old and the new name. You tick what you want and say yes to a question.

- **Only capitals change**, in the name and the plural. The recipes themselves are not written: Mealie shows the new name in each of them. Everything else about the food stays, and Companion compares
  all of it after each save and stops if something else changed.
- **Twins are not renamed.** With both "Olive Oil" and "olive oil" in Mealie, merge them first under Foods that may be the same.
- **"Not this one"** keeps a food as it is, until you press "Offer again". Undo does the same: a food you take back is not offered again.
- **The original names.** Before the first rename, Companion saves how all your foods are called (`food-originals.json` in its data folder). Each style is made from those names, so changing to `upper` and back
  loses nothing. **Put the original names back** gives every food that Companion renamed its first name again, except those that someone called otherwise, merged or deleted since. You can also download the list. If the file is lost, Companion makes it again
  and says so on this page: it keeps the original names of the foods it renamed in a second place (`food-names.json`).
  If that file is damaged, nothing is renamed. Companion's own backup (Settings, Backup) has the original names too, so keep one after the first rename. A backup made while the file is damaged has everything else, and says that the names are missing.
- **By itself** (`RENAME_FOODS`, Settings, Ingredients, Advanced options, off): Companion then renames all foods that are not written that way, and looks every 10 minutes for new ones. Settings
  says how many that are before you save it. The same rules count, and History has one entry for each time. Before more than 20 foods at once there must be a backup of Mealie from the last 24
  hours that opens; Companion makes one itself, and without one it renames nothing and says why on this page. When Companion may not make one, or it failed, the page then has **Go on without a backup**: a question with a warning and what Undo covers
  (only the names), and a yes counts for those foods and that one time. When that ends early, the rest waits for a backup again, however few they are. A dry run and Stop on Home stop it too. A food that you gave its old name again in Mealie, or that Mealie refused, is
  not tried again. After an error of Mealie on one food it tries that food again after half an hour, after three hours, and then once a day, and names it on this page. Putting the original names back
  switches this off.
- A name that was all capitals (or all small) before Companion: only the brands and places that Companion knows get their capital.
- What another program keeps as text, such as a shopping list that is there already, does not follow.
- In a dry run you can look, but nothing is renamed or undone.

### Import files (recipes from PDFs and photos)
The page **Import files** (linked on Home; it needs its own permission, which only admins have at first) makes recipes from JPG, PNG, WebP and HEIC photos and PDFs: at most 30 files,
20 MB each and 100 MB together. Mealie does the work with **the AI provider that is set up in Mealie itself**, not with Companion's AI. Mealie v3.33.0 can do it;
for an older one that can't, the page says so. For photos and scanned PDFs that provider has to be able to read pictures.

- **Each file is a recipe**, or all files together are one, for photos of several pages. You can let Mealie make new tags and categories (off at first).
- You see a list and say yes once. Mealie then makes one recipe at a time, and you can stop before the next. In a dry run nothing is sent.
- For each file you see the new recipe or why there is none. Failed ones can be tried again without choosing the files again.
- Mealie's AI can put the whole text of a step in its title too. Companion takes such a title out of the recipe it just made: only one that says the same as the step or its first
  sentence, never the step itself, and a short name such as "Bake" stays. History has Undo. Not while steps are kept in a dry run, or for a recipe Companion leaves alone.
- **Nothing is sent twice by itself.** Without a clear answer, or after a restart in the middle, it says "Not sure": look in Mealie first.
- **No undo in Companion:** delete a recipe you don't want in Mealie. The recipes belong to Companion's own Mealie account, and History says who asked for them.
  If Companion only handles recipes with a tag or of some people (`ONLY_TAG`, `ONLY_USERS`), it leaves the new ones alone unless they fit that.
- **A pause of Companion's AI holds nothing back here.** The page says so: if Mealie uses the same AI, wait until it is back.
- The files are in the folder `imports` in the data folder until their recipe is made, you remove them, or 7 days have passed. Each person only sees their own.
- A reverse proxy in front of Companion or Mealie can have a lower limit for uploads, or stop waiting before the AI is done.

### Foods that may be the same
Mealie easily ends up with "egg" and "eggs", or "tbsp" and "tablespoon". The page **Foods that may be the same** (linked on Home and What's missing; it
needs the right to change settings) lists such pairs, for foods and for units, with the reason and how many recipes use each. Companion only
looks when you press **Look now**, and changes nothing by that.

- **Plain rules, no AI.** Two names count as the same when only the spelling differs: capitals, spaces, accents, hyphens, a plural, or two known
  spellings of a word (yogurt, yoghurt). Also when Mealie has the one as the plural or an alias of the other. A plural that is something else is
  left out (cayenne pepper, cayenne peppers). "Brown sugar" and "sugar" are never on the list, and neither are units with a different standard
  size. Typing mistakes and other words for the same thing are not found.
- **Not the same** takes a pair off the list for good; "Show again" at the bottom brings it back. Nothing changes in Mealie by that. If Companion
  can't read its list of those pairs any more, it shows none and merges nothing until an admin has looked at that on the page.
- **Merging can't be undone**, not by Companion and not by Mealie. So Companion never does it by itself: only a household admin can, one pair at a
  time, after a question that names both and every recipe that changes. You choose which one is kept.
- It needs a backup of Mealie from the last 24 hours that Companion saw open; the question has a button to make one. It does not work in a dry run,
  while writing is stopped, when anything changed since you saw the question, or when a recipe with your `LEAVE_ALONE_TAG` uses the food.
- The one that is kept first gets the other names as aliases, so that Mealie still knows them. A name that a third food or unit has too is left
  out, and so is an abbreviation of one letter; the question says so. If saving the aliases fails, nothing is merged. When it stops after that, the
  page and History say which names the kept one has now.
- Companion keeps a copy of each recipe that will change, in the folder `merges` in its data folder, and reads all recipes before and after.
  Anything but the food or unit that is different is shown on the page and in History, and there are no other merges until someone has looked.
  The other foods and units are compared too. If Mealie gives no answer, Companion looks at what is there and never asks for the same merge again
  by itself. That also works after a restart; what it can't compare any more, it says.
- Right before the merge it looks once more whether a recipe changed. A recipe that starts to use the food in the very last moment is merged too,
  without a copy of how it was: Companion names it afterwards. And if someone changes the kept one in Mealie in the same second as Companion
  saves its aliases, that change is lost without a word. So don't edit in Mealie while a merge runs.
- An older Undo of the ingredients of those recipes does not work any more after a merge, because the old food is gone. Companion refuses
  every save that would use a food it merged away: Mealie would make it again.
- Companion does not look at shopping lists, cookbooks and meal plan rules.

### Source links (web pages that are gone)
Web sites disappear. The page **Source links** (linked on Home and on What's missing; it needs the right to change settings) lists the recipes
whose web page is gone, with a link to the recipe in Mealie and the address. It only tells you: nothing is changed in Mealie, so it also works
in a dry run.

- Companion only looks when you press **Look now**, never by itself. You see how far it is and can stop it. One look asks up to 300 addresses;
  the next one goes on with the rest, and does not ask again for what was clear in the last 24 hours. An address on several recipes is asked once.
- **Gone** means that the site says "not found" (404) or "removed" (410), or that the site's name does not exist any more, twice, at least two
  minutes apart. A site with several internet addresses is asked at another one the second time. When no other page can be opened either,
  nothing is called gone: then it may be your own internet connection or DNS.
- **Not sure** is a list of its own: sites that keep programs out or want you to sign in, sites with a problem, no answer in time, trouble with
  the certificate, or a site that sends you to its front page or to another site where the page is not found. Such pages often work in your
  browser. Addresses that Companion does not visit are here too: not public, or with an unusual port. A source that is no web address
  ("Grandma's book") is only counted.
- Open the address yourself before you change anything. A site can answer "not found" to programs only, and a DNS filter at home can hide a site.
  The other way around, a page can be listed as there while the recipe on it is not: Companion does not read the page.
- **Who visits the sites:** Companion itself, from your server, because Mealie gives the same answer for a page that is gone and a page without a
  recipe. A site sees your internet address, as when you open its page, but no cookies and nothing about you, Mealie or your recipes. Companion
  only visits public addresses, never one in your home, one at a time and with a pause between two pages of the same site. A site that gives
  trouble three times in a row is left alone until the next look.
- When you change the address of a recipe in Mealie, the old result does not count for it any more. Easy to follow copies are left out.

### Repair an import
Text from under a video often becomes a recipe with the first ingredient as its title and the whole method in one step. The page **Repair an import** (linked on Home, and on
the page of a recipe that looks like that; it needs the right to approve) lists such recipes. It works by rules, without AI, and only for recipes in English.

- **You decide.** Looking only reads, and starts when you press the button. Companion never repairs by itself, and there is no button for all of them.
- **One recipe at a time:** each change has its reason and a tick. After that you see the whole recipe as it is and as it will be, and say yes. If it was edited in the
  meantime, nothing is changed. The words are moved, never rewritten; a new title is only a suggestion, and you can type your own.
- **A substitute** ("you can use marinara sauce") needs that food in Mealie. If it is not there, Companion adds it only when you tick that.
- **Only a garnish line** is a list of its own, for recipes that are fine: a line such as "basil, pine nuts & chives for garnish" can become a line for each food. Like all
  of this, only after your yes.
- **It is fine as it is** takes a recipe off the list until its words change. You can take that back under "Fine as they are".
- **An Easy to follow copy** can be repaired with the recipe, with a tick of its own: it gets the same title, lines and description, and its steps keep their words. No AI is
  asked. Where the two were not the same before, the copy is never written over: the page shows what you could change there yourself.
- **Run again** (Advanced options on the page of a repaired recipe, listed under "Repaired") offers the changes you left out, and the copy if it was not repaired yet.
- **Undo** is on the History page, one for the recipe and one for its copy. Recipes that Companion leaves alone are not listed, and a dry run writes nothing.

### Same recipes (what you may have twice)
The page **Same recipes** (linked on Home and on What's missing; it needs the right to change settings) lists two recipes that are possibly the
same, with the reason and a link to both in Mealie. It only tells you: nothing is changed or deleted in Mealie, the AI is asked nothing, and it
also works in a dry run.

- **Likely:** the same web address, the same or nearly the same name, or almost the same ingredients with the same amounts. Words like "best",
  "easy" and "recipe" in a name don't count, and ingredients that are still text count as well. The page of a site for phones or to print is the
  same address.
- **Less likely:** a food that only one of the two has, such as ground beef in one and ground turkey in the other: the reason names it. It stays
  under Likely when the web address is the same too, or when the name is the same and one of them only has something extra. Also here: the same name or web address with other ingredients, the same dish from two web
  pages with other amounts, and the same name when the ingredients could not be compared. These are often two different recipes.
- **Exactly the same ingredients**, and that one looks like a copy of the other, is only said when every word and number of the lines is the same.
  Only the spelling ("1-1/2 cups" or "1½ cup"), the order, and whether a line was read into amount, unit and food may differ.
- A number behind a name, as in "Pizza dough (12)", is only taken for the mark of a copy when there is also a recipe with the name without it.
- Ingredients alone only count with at least five of them and mostly the same amounts, because many cakes are made of the same things. So a recipe
  that was renamed and also scaled is not found. Steps are not compared.
- **Not the same** puts a pair away, in Companion only; use it also for a copy you want to keep. It is under the filter "Not the same", where
  **List again** brings it back. Companion's own backup file does not have these choices.
- Mealie is only read when you press **Look now**, one recipe at a time, and you can stop it. After that only the recipes that were changed are
  read again. The result stays until the next look, also when you deleted one of the two in Mealie. At most 500 pairs of each kind are listed.
- Easy to follow copies are left out. Recipes with your `LEAVE_ALONE_TAG` are in it like all others.

### From the recipe's page (author, nutrition and more)
Mealie keeps the link to a recipe's web page, but not who wrote it. The page **From the recipe's page** (linked on Home and on What's missing; it
needs the right to change settings) keeps the author with the recipe, and
fills in nutrition, cuisine and diet that are still empty in Mealie.

- Find a recipe and press **Look at the recipe's page**. Mealie then visits the recipe's source page once. Some pages keep the author's
  name in a place that Mealie does not pass on. Only then Companion visits that page once itself, as carefully as for
  [Source links](#source-links-web-pages-that-are-gone): only a public address, without cookies or anything about you. The AI is asked nothing. You see what the page says, and nothing is changed until you press **Keep with the recipe**. Undo is on the History page.
  While the dry run is on, the button is **Do this one for real**, with a question first, here and for the other things below.
- Kept is only what the page publishes in its recipe data: the author's name, their web and social links and email address, and the name of the
  site. Phone numbers and postal addresses are left out. When the page names no author, nothing is kept: Companion never guesses one.
- It is kept in the recipe's extra fields ("API extras", under `mealieCompanionAuthor`), so it is in Mealie's backups too. Mealie does not show
  those to readers; Companion's page does. The source link in Mealie is never changed.
- An author that is there already stays, unless you press **Replace it**.
- `KEEP_AUTHOR` (Settings, General; default `false`) does this by itself for recipes added from then on, one at each check. Every page is asked
  once: when it fails, Companion does not try again, but you can. Older recipes are never looked up by themselves, also not with
  "Include older recipes". In a dry run it waits.
  Companion never visits a site itself for this: an author's name that Mealie does not pass on is left out, and so is a list of authors that is
  not complete. You can still look such a recipe up yourself.
- The same look also shows **nutrition, serving size, cuisine and diet** when the page publishes them and Mealie has nothing there yet. Each
  has its own box to tick; **Add to the recipe** adds only what is ticked, with one undo. This is never done by itself.
  - Nutrition is filled in only from one clear number (g and mg are converted, kJ becomes kcal). "2-3 g", "<1 g", "1,200 mg", or salt without
    a unit is left out, and the page says so. A value that is there is never replaced. Mealie shows nutrition only when that is on in the
    recipe's own settings, which Companion does not change.
  - The serving size has no place in Mealie, so it is kept in the extra fields, under `mealieCompanionServingSize`. (`mealieCompanionPage`
    there says when Companion added something.)
  - Cuisine and diet are offered as tags, by the rules of your tag lists. A tag that Mealie has is ticked; a new one is not, and neither is a
    diet that the ingredients contradict or that Companion is not sure about. A new tag stays in Mealie after an undo, and when
    Mealie refuses the recipe after the tag was made; Companion then says so.
- An Easy to follow copy gets the author when the original had one at the moment the copy was made. It is not added to a copy later.

### Parsing
| Setting | Default | What it does |
|---|---|---|
| `PARSER` | `nlp` | Which of Mealie's parsers: `nlp`, `brute` or `openai` (Mealie's AI parser) |
| `MIN_CONFIDENCE` | `0.85` | A line the parser is less sure about (0 to 1) stays as text and gets the review tag. Just under it, a line with words in brackets at the end is parsed once more without them (not with the `openai` parser) |
| `REVIEW_TAG` | `Needs review` | The tag for recipes that need a look. Empty = no tag |
| `DONE_TAG` | *(empty)* | A tag for each recipe whose ingredients Companion has done from now on, for example `Parsed by Companion`, to find them in Mealie. A tag of its own, not one of the others here. Empty = no tag |
| `CREATE_FOODS` | `list` | Add foods Mealie does not know yet, when a recipe needs one: `off`, `list` (only foods on the food list) or `any`. An installation from before the food list that never set it stays `off`; `true` means `any`, `false` means `off`. See below. Needs "User can manage group data"; without it the name stays in the note, and Home says so |
| `FOOD_NAMES` | `lower` | How Companion writes the name of a food it adds: `lower`, `all_lower`, `title`, `sentence`, `upper` or `as_written`. See below |
| `MY_FOOD_NAMES` | none | Brands and other names in foods that Companion does not know, with commas: `Fage, Club House`. Always written just as you type them, with each choice of `FOOD_NAMES` except `as_written` |
| `RENAME_FOODS` | `false` | Rename the foods in Mealie that are not written like `FOOD_NAMES`, by itself: those there now and later ones. See [Names of foods](#names-of-foods-one-way-of-writing-them) |
| `NEW_FOODS_PER_RECIPE` | `20` | With `CREATE_FOODS`: so many new foods at most from one recipe. Lines above it stay as text and get the review tag. 0 = no limit |
| `NEW_FOODS_PER_DAY` | `100` | The same for all recipes together in 24 hours. 0 = no limit |
| `AI_FOODS` | `false` | Let the AI pick a food that is already in Mealie when Companion finds none. See below. Needs the AI |
| `SPLIT_TWO_FOODS` | `true` | "Salt and pepper to taste" becomes a line for salt and a line for pepper. See below |
| `BACKFILL` | `false` | Also work on recipes that were in Mealie before Companion. That can be your whole library: look at the dry run first |

**The food list** (`CREATE_FOODS=list`): Companion comes with a list of about 1500 common foods, Canadian names first, then American, Mexican, South
American and European ones ([`known_foods.txt`](companion/known_foods.txt)). A missing food is only made when a recipe needs it and it is on that list or
on your own, and it gets the main name there: "beetroot" becomes beet. When Mealie has the food under another name of the list, that one is used and none is made.
What is not on the list stays in the note, and Companion asks you about it (see below). Your own list goes before the one that comes with Companion, and no update
changes it (`food-list.json` in Companion's data folder). The page **Food list** is linked on Home, and in Settings beside `CREATE_FOODS`. It needs the permission Change settings:
- Find a food on both lists, add your own foods with other names for exactly the same food, and **block** a food: that one is never made, also not with `any`.
- With the AI set up, a button at a food of your own asks it for other names. Nothing is ticked: you choose.
- **Learned words:** what you said about words that were not found. Change or forget them. Recipes that were done keep what they have.
- **Add all to Mealie**, for a whole group of the list. You see how many and which first. What Mealie has under any name is skipped, and so is what you blocked. It follows the dry run of
  Ingredients, `NEW_FOODS_PER_DAY` does not count for it, and Stop works. There is no Undo: new foods stay in Mealie. You don't need this, as Companion makes a food when a recipe needs it.
- Under Advanced options: your own list as a text file, to download or to add from. A line that can't be used is named with its number, and you see the rest before it is saved. Blocked foods
  and learned words are not in that file.

With `CREATE_FOODS` on `list` or `any`, Companion does not add a food whose name looks like a piece of a line: with an amount or brackets in it, only a unit, a
part of a sentence, very long, or with a word about preparing it ("crushed cookies"). Names of products such as "crushed tomatoes" and "hot sauce"
are fine. Such a line keeps its amount and unit, and the name stays in the note, as with `CREATE_FOODS` off. The dry run says why. The page [New foods](#new-foods) shows what was added.

**A food that is not found:** the rest of the recipe is done right away. The line gets its amount and unit, the name stays in the note, and the word waits under
**Waiting**, once for all recipes that use it: "I can't find “oerio”. Did you mean Oreo?"
- **Yes, change it**, **It is right: add this food** (it goes on your own list), **Something else** (type the proper name, or pick one), or **Keep as text** (not asked again).
- More than five recipes are done in the background, with progress and a Stop button.
- When no line could be changed, nothing is learned.
- The guess comes from the spelling, compared with Mealie's foods and the food list. No AI is needed. Only when the spelling finds nothing and `AI_FOODS` is on, the AI is asked,
  once for each word, and the card says that it was the AI. A guess alone never changes anything.
- One answer finishes all lines with that word. Only those lines change, and what belongs to them: the other measurement, a substitute, the link in a step. The recipe is not read
  again, and the AI does no work for it. A line that someone changed in Mealie meanwhile is left alone.
- Companion remembers the answer. The next recipe with that word is done without a question, and History says "Learned word".
- With **Something else** you can also save the word as another name of that food in Mealie (off by default).
- **Undo** in History puts the lines of that recipe back and forgets the word, so it waits again. A food that was made, and another name you saved in Mealie, stay there.
- An Easy to follow copy that was there already follows by the rules of `EASY_SYNC`, as with any edit, also after Undo.
- You are asked with every choice of `CREATE_FOODS`, also `off`: that setting is about foods that Companion makes by itself. In a dry run the card shows, and an answer only says what it would do.

**How food names are written** (`FOOD_NAMES`, under Advanced options), for each food that Companion adds. Only capitals change, never a letter:

| Choice | "Olive Oil" | "greek yogurt" |
|---|---|---|
| `lower` (default) | olive oil | Greek yogurt |
| `all_lower` | olive oil | greek yogurt |
| `title` | Olive Oil | Greek Yogurt |
| `sentence` | Olive oil | Greek yogurt |
| `upper` | OLIVE OIL | GREEK YOGURT |
| `as_written` | Olive Oil | greek yogurt |

Companion has a list of names that keep their capital: countries, places and well-known brands. Another word with a capital keeps it in `lower` when the words before it have none
("smoked Fage"), because it can be a brand; common food words never do ("smoked paprika"). `lower` is meant for English: in German every noun has a capital, so choose `sentence` or `as_written` there. A food that is in Mealie already is found whatever its capitals are, and keeps its name.

**My own names** (`MY_FOOD_NAMES`, under Advanced options): brands or other names that the list does not have, with commas, such as `Fage, Club House`. They are written just as you type them, wherever
they are whole words in a name, before Companion's own list, and also with `all_lower` and `upper`. At most 200, each at most 60 characters. A name can't be there twice with other capitals.
They help in other languages too. While `RENAME_FOODS` is on, Settings first says how many foods a change renames.

**Two foods in one line** (`SPLIT_TWO_FOODS`, on by default, under Advanced options): "Salt and freshly ground black pepper, to taste" becomes two lines, salt and pepper, both linked,
each with "to taste" in the note. Only when it is certain: two foods with "and" or "&" between them, each exactly one food in Mealie, no amount, and either salt is one of them or
the line ends with words such as "to taste" or "for serving". "1 tsp salt and pepper" and "macaroni and cheese" stay as they are, and so does the line when Mealie has one food called
"salt and pepper", or when the recipe has an Easy to follow copy already. A step that links to the old line links to both. Undo makes it one line again. Pepper alone, such as "Pepper to taste", is black pepper too when Mealie has only that one.

**Foods chosen by the AI** (`AI_FOODS`): with "lavender" in Mealie, "1 tbsp dry lavender buds" becomes 1 tablespoon lavender, with "dry, buds" in the note.
- Companion makes a short list of foods whose whole name is in the line, and the AI only says which one, or none. It never writes text and never makes a food.
- Companion's own rules come first and last. Where a word may make it another product, the AI is not even asked: coconut milk is not milk, and dried
  cranberries are not cranberries. Nor about the second food of a line ("oil or butter"). If the AI is not sure, the line is done as without it.
- With `CREATE_FOODS` on `list` or `any`, a food the AI finds goes before making a new one.
- For a word that is not found at all, the AI may also suggest what was meant (see "A food that is not found" above). That is only shown to you.
- The dry run and the history say "food chosen by the AI", and the recipe gets the `AI_TAG`. **Do this one for real** writes the food you saw: the AI is not asked again.
- Parsing goes on without the AI while it is paused, busy with something else, or silent (then it is left alone for 5 minutes). Such a recipe is **not** done
  again by itself when the AI is back; `process <recipe-slug>` does its lines that are still text. In a dry run it follows `AI_DURING_DRY_RUN`.
- With many new recipes and a slow AI, a check stops after about 10 minutes and the other recipes come in the next one.
- It can still be wrong about a rare name (bear garlic is not garlic): all the words stay in the line, so look at the Dry run page first. A model that thinks long
  before it answers may not get to an answer here; one without thinking (often called “instruct”) works best.

### Leave a recipe alone
Set `LEAVE_ALONE_TAG` (Settings, General) to the name of a tag, for example `Hands off`, and put that tag on a recipe
in Mealie. Companion then never changes it: no parsing, no tags, no clearer steps, also not when someone presses
Approve or runs a command. Only Undo still works. Take the tag off and the recipe counts as any other again. Empty
(the default) = no such tag. A suggestion that waited already stays on the Waiting page, says so, and has no Approve until the tag is off.

### Archive old or failed recipes
Mealie has no archive. Set `ARCHIVE_TAG` (Settings, General, Advanced options) to the name of a tag, for example `Archive`, and the page of one
recipe (the button **Send to Companion** in Mealie) gets a button that puts this tag on the recipe, or takes it off again. It asks first, and
Undo is on the History page. The tag is made in Mealie when it is first needed. You can also put it on or take it off in Mealie yourself.
- Companion leaves an archived recipe alone as with `LEAVE_ALONE_TAG`, and it is not on Older recipes, What's missing, Same recipes or
  Source links. Suggestions that waited already stay on the Waiting page, marked as archived. When it uses a food, that food still can't be merged away.
- **Mealie's own list of all recipes and its search still show it.** To keep archived recipes out of a cookbook, give that cookbook in
  Mealie a filter that leaves out this tag.
- A recipe with your `LEAVE_ALONE_TAG` too has no button: that tag goes first. An Easy to follow copy has none either.
- It has to be a tag of its own, not one that another setting uses. The AI never uses it, and it is never tidied away.
- Another name, or none (the default), changes nothing in Mealie: the old tag stays on its recipes, and Companion counts them as any other again.
- While the dry run is on, the button only shows what it would do.

**Try Companion on a few recipes first:** set `ONLY_TAG` (Settings, General, Advanced options) to the name of a tag. While it is
set, Companion by itself only works on recipes with that tag: new ones, the AI, measurements, titles, authors, tags, easy copies (by the
tags of their original), the dry run, and the pages Older recipes and Easy to follow. The others are not marked as done: they wait, and go on
when they get the tag or the setting is empty again. It does not make Companion do older recipes that it would not do otherwise. Tags
that are on no recipe are not deleted without asking meanwhile. What you press or approve for one recipe still works, and so do the
commands. `LEAVE_ALONE_TAG` goes first when a recipe has both. Empty (the default) = all recipes.

**Only for some people:** `ONLY_USERS` (Settings, General, Advanced options) does the same with who added the recipe to Mealie: tick the
people there. In `settings.yml` it holds their ids in Mealie, so a new name changes nothing. With `ONLY_TAG` too, a recipe needs both. A recipe
that does not say who added it is left alone meanwhile. Someone who is gone from Mealie stays on the list as "no longer in Mealie" until you
untick them. An easy copy goes by its original. Nobody ticked (the default) = everyone's recipes.

**Only stop the questions:** press **Leave as is** on a card of the Waiting page. Everything that waits for that recipe is
put away, and Companion asks and changes nothing more by itself: no clearer steps, step names, titles, tags, easy copies or other
measurements. The page Older recipes passes it over too. New ingredients are still read, Undo works, and you can still ask for one of these things yourself. It ends
when someone changes the recipe in Mealie (name, description, times, servings, ingredients, steps or notes; rating it, cooking it
or changing its tags does not count), or when you press **Ask again** at the bottom of the Waiting page.

### Limits
Under Settings, General, most of them in **Advanced options**. The values shown are what Companion does when you change nothing.

| Setting | Default | What it does |
|---|---|---|
| `RECIPES_PER_CHECK` | `25` | Recipes handled per check, at most (1 to 100). The rest waits for the next check |
| `ATTEMPTS_PER_RECIPE` | `3` | A recipe that fails this many times (1 to 10) is skipped until someone edits it |
| `SELF_TEST_MINUTES` | `60` | How often the parser is tested on a simple line (5 to 60). While the test fails, at every check |
| `POLL_SECONDS` | `120` | Seconds between two checks for new recipes (10 or more) |
| `SETTLE_SECONDS` | `60` | A new recipe is left alone until nobody edited it for so many seconds |
| `STALE_SECONDS` | `1800` | Seconds without reaching Mealie before the health check fails. Longer than `POLL_SECONDS` |
| `LOG_LEVEL` | `INFO` | How much the log shows: `DEBUG`, `INFO`, `WARNING` or `ERROR` |

### Backups of Mealie
Mealie has no scheduled backups. Companion can ask it for a full one: `MEALIE_BACKUP=daily` or `weekly` (Settings,
Mealie), at `MEALIE_BACKUP_TIME` (03:30, in the container's time zone). Off by default.

- Companion's Mealie user must be a **Mealie admin**.
- `MEALIE_BACKUP_KEEP` (7) is how many **scheduled** backups stay; 0 = all. Ones made by hand or another way are never
  deleted. A backup Mealie never confirmed (no answer in time, or others made at the same moment) is not cleaned up
  either: delete it in Mealie.
- A backup made by hand can have a label. Mealie names the files itself, so the label is only in Companion's list.
- **Each new backup is checked** (`MEALIE_BACKUP_CHECK`, on by default): Companion fetches the whole file from Mealie, looks whether it
  opens and holds what Mealie needs, counts the recipes, and deletes its copy. That copy has everything in it, passwords in scrambled form
  too; it is readable by Companion's user only and needs free space in the data folder for one backup, plus 500 MB. A damaged backup
  gives a warning, is made again an hour later (at most 3 tries), does not count as one that is kept, and no older one is
  deleted because of it. If a check can't be done (no answer, no space, over 30 minutes or 20 GB), Companion says why and the
  backup counts as usual, but the last one that was seen to open is only deleted once a newer one was. The check says that the file opens, **not** that a restore will work.
- The dry run does not stop backups: a backup changes no recipe.
- Before many recipes are changed at once, Companion **offers** a backup: in the question when you turn the dry run off, and
  when you switch on "Include older recipes" while it is off. It says when it last made one. You can go on without.
- The files are on the same server as Mealie, so copy them somewhere else now and then. Restoring is done in Mealie.
- **Settings, Backup** shows the last and next one and has "Back up Mealie now", and "Check" for each backup Companion made. Commands: `mealie-backup now`,
  `mealie-backup list`; `mealie-backup now --label "Before a big change"`.

### Backup
**Settings, Backup** (Mealie admins only) downloads one file with the settings, the tag list, people and groups, and
everyone's choices for their own messages. After a first rename it also has the original names of foods (see [Names of foods](#names-of-foods-one-way-of-writing-them)). Restoring first shows what would change; you choose which parts you want
back. How it was before is saved in `backups/` in the data folder.

- **Not in it**, so nobody can use the file to get in: the Mealie token, `NOTIFY_URL`, the AI key, access keys and
  people's message addresses. It does have the names of people, so keep it to yourself.
- Recipes, the history and the undo data are not in it either. To keep those, copy the whole data folder.
- On a new server: connect to Mealie first, then restore. The Mealie address is never restored. If the backup has
  another AI server, the AI key is removed: a key is only sent to the server it was entered for.
- **Original names of foods** are parts of their own, and only for the same Mealie. One adds the names that are not here. The other also goes over different names that are here: it is
  off until you choose it, and says how many of those are newer. Choose it when Companion lost its files and saved the names again later. Mealie itself is not changed by either: that is
  the button "Put the original names back" on the page Names of foods.
```bash
docker exec mealie-companion companion backup                        # saves the file in /data/backups
docker exec mealie-companion companion restore <file>                # shows what would change
docker exec mealie-companion companion restore <file> --apply        # does it (--only settings: just that part; --only originals-here: see above)
```

## Web page (beta)
`http://<your server>:9926` shows whether Companion, Mealie and the AI are fine, what is waiting
for you and the latest changes. **Waiting**, **History**, **Tags**, **Settings** and **People** have their own
pages. On a phone, most of them are behind the **More** button.

- **Sign in with your own Mealie account.** Mealie admins can do everything; what others can do is up to you
  (see **People** below). Companion passes the password on to Mealie once and never stores or logs it. Accounts
  with single sign-on can't sign in yet.
- **Your picture** in the menu is your Mealie profile picture. Change it in Mealie; Companion shows the new one within
  about 10 minutes. Admins also see everyone's picture under People.
- **Wrong passwords:** after `SIGNIN_TRIES` (3) wrong ones a name or visitor waits
  `SIGNIN_WAIT_MINUTES` (15). Mealie locks an account for a day at 5 wrong passwords and its count
  does not go down by waiting, so after 4 in a day Companion stops passing on that name for a day.
  Restarting Companion ends the wait.
- **Connection lost?** If the token was deleted in Mealie, Home shows **Connect again**.
- **Remember me** keeps you signed in on that device for `REMEMBER_DAYS` (30 at most, 0 = off), also after a restart.
  Without it, a restart signs you out. Read [what is kept, and the risks](#remember-me-what-is-kept-and-the-risks).
- **Version** (under Settings) shows which build you run, whether it is the latest one for your image, the release
  notes, and what a newer one would bring. Home says so too when there is a newer one. For this Companion asks GitHub
  twice a day; nothing about you or your recipes is sent. `UPDATE_CHECK=false` turns it off: then it never asks, and
  the release notes of your own version are still there. Companion never updates itself.
- `WEB_PORT=off` in Docker turns the page off.

**What Companion is doing, and Stop**
- While Companion works on recipes by itself, Home shows the step, the recipe and how far it is, and under **What waits** what
  comes next, for each step. It keeps itself up to date. What needs your OK is not in there: that is under Waiting.
- **Stop** finishes the recipe it is busy with (with the AI that can take a few minutes) and then starts no other. Companion
  stays stopped, also after a restart, until someone presses **Continue**. Home says who stopped it and since when. The button is always there, also when nothing waits and in a dry run.
- While it is stopped, Companion changes no recipe, deletes no tag and asks the AI nothing by itself. It still checks the
  connection, makes backups of Mealie and keeps the list of what waits. Your own buttons, commands and access keys still work.
- Everyone who sees Home sees this; the buttons are for people who may change the settings.
- It is not an error, and not the same as writing that stopped (see [Commands](#commands)). The file is
  `background-stopped.json` in the data folder; without the web page, deleting it is the same as Continue.

**A button in Mealie: Send to Companion** (AI on)
- Opens one recipe in Companion from its own page in Mealie. There you ask the AI for clearer steps, step names, an Easy to follow
  copy (with `EASY` on) or tags. The answer waits under **Waiting**; nothing changes in Mealie before you approve it.
- **Add it once, in Mealie:** Companion's **Settings** page shows, at the bottom, the address to copy and a link to Mealie's
  page for it (`<your Mealie>/group/data/recipe-actions`). Title `Send to Companion`, type **Link**, URL
  `http://<your server>:9926/recipe/${id}`, or your `PUBLIC_ADDRESS` with `/recipe/${id}`. Mealie asks for the right to organize there.
- It works only where that address can be reached. Opening it starts nothing: you press a button there. Not signed in yet? Then
  you go on to the recipe after signing in. It is for people who may approve.
- You can ask for something that is off for new recipes, and for recipes outside `ONLY_TAG` and `ONLY_USERS`: it is your own choice.
  The AI is not asked about a recipe with your `LEAVE_ALONE_TAG`, one left as it is, or an Easy to follow copy.

**People: who can do what** (only for Mealie admins)
- Someone who signs in for the first time only sees a page that says to ask their household admin. They then
  wait for you under **People**, with a number in the menu. Choose a group for them; it counts at once.
- **Groups** say what their people can do. There are three to start with: **No access**, **Look only** and **Family**
  (look, approve, undo). Change them, delete them or add your own; only No access always stays as it is.
- **Only for one person:** on their page you can say yes or no to each thing, whatever the group says. **Same as
  the group again** takes that back.
- **New people start in** another group if you like. Everyone with an account in your Mealie group can sign in, so
  think twice before you choose more than Look only.

| Permission | What it opens |
|---|---|
| See Home and History | Those two pages. Comes with every other permission |
| Approve or reject | Step suggestions, tag suggestions and new names under Waiting. Also making easy copies, for older recipes too |
| Undo changes | The Undo buttons |
| Change the tags | All Tags pages, so also whether the AI asks before it adds tags |
| Delete unused tags | Those under Waiting, and the option "Tidy tags" (with Change the tags) |
| Import files | Make recipes from photos and PDFs with the AI in Mealie, which can cost money. Only admins have it until you give it to a group or a person |
| Change settings | Settings, the dry run included. Not the connection to Mealie, Notifications, Sign-in and People: those stay with admins |

These are Companion's own groups; they have nothing to do with the groups and households in Mealie. Companion makes
every change in Mealie with its own account and remembers who pressed the button. It is all in `users.json` in the
data folder. If that file gets damaged, only admins can use the page until it is repaired or removed.

**Through a reverse proxy (beta, not tested yet):** never forward the port itself to the internet, because
passwords would travel unencrypted. Use a subdomain of its own with https, and set these on the
Settings page (or in `settings.yml`):

| Setting | Example | Why |
|---|---|---|
| `PUBLIC_ADDRESS` | `https://companion.example.com` | Companion refuses names it does not know |
| `TRUSTED_PROXY` | `172.18.0.5` or `172.18.0.0/16` | the proxy's address, so Companion sees the real visitor |
| `MEALIE_LINK` | `https://recipes.example.com` | Mealie's public address, for the links to Mealie |
| `MEALIE_LINK_USE` | `public`, `home` or `auto` | which address those links open; `auto` = home address on your home network, otherwise the public one |

The proxy must pass on the `Host` header and set `X-Forwarded-For` and `X-Forwarded-Proto`. The
first setup only works from your home network. For fail2ban and the like, each failed sign-in is
one warning in the container's log (so not with `LOG_LEVEL: ERROR`):
```
2026-12-15 20:15:42 WARNING Failed sign-in from 198.51.100.7: wrong name or password
```

### Remember me: what is kept, and the risks
Companion never keeps your password. With "Remember me" it keeps your **Mealie sign-in token** in `remembered.json` in
the data folder. That token lets whoever has it do what you can do in Mealie, so:

| Protection | What it does |
|---|---|
| Encrypted (AES-256-GCM) | The key is made from the cookie in your browser and is never written on the server. The file, or a copy of the data folder, does not open without that cookie |
| Off unless you tick it | Without "Remember me" nothing is written down |
| It ends | After `REMEMBER_DAYS`, counted from when you typed your password. Using Companion does not make it longer |
| Checked in Mealie | Every few minutes while you use Companion, and always after a restart. Removed from Mealie or no longer an admin: that counts here too |
| Not in backups | A backup from the Backup page does not have it. The file can only be read by Companion's own user and root |

**The risks that stay**
- **Someone who uses your device** or copies its cookies can open Companion as you. Only use it on a device of your own
  that has a lock.
- **Someone who controls the running server** (root, or access to Docker) can read the tokens from Companion's memory,
  with or without "Remember me". With it they are there for longer.
- **Without https** your password and your cookie travel unencrypted, so others on the same network could read them. That
  is true for every sign-in, but this cookie works for longer. Use https if you don't trust everyone on your network.
- **A token that was already stolen** keeps working in Mealie after you sign out here, until its own end (`TOKEN_TIME` in
  Mealie, 48 hours unless you changed it). Someone who has it can renew it in Mealie. Changing your password in Mealie stops it.

**Lost a device?** Sign in on another one, open the menu under your name and choose **Sign out on every device** (it is
there when another device remembers you). Then change your password in Mealie: that ends every Mealie sign-in from before.
To sign everyone out: set `REMEMBER_DAYS` to 0 and restart Companion.

If Companion was off for longer than `TOKEN_TIME`, or restarted and you did not open it for that long, you have to sign
in again: without your cookie Companion can't renew the token.

## Access keys: home dashboards, Home Assistant and scripts (beta)
**Settings, Access keys** (Mealie admins only) makes a key with which something can read Companion without signing in.
There are none until you make one. A key is shown once and only a hash of it is stored; make one for each thing that
uses it, so you can remove one without breaking the others.

Send it in a header, never in the address: `Authorization: Bearer mck_...`

**[docs/API.md](docs/API.md) has the details:** every address and field, errors, limits, examples for `curl` and Home
Assistant, and a small helper program for the computer that runs the AI.

| Address | What it gives |
|---|---|
| `GET /api/v1/status` | One flat list: `state` (`ok`, `look`, `problem`, `starting`), `waiting`, `changed_today`, `last_check`, `mealie`, `ai`, `problem`, `working_on` with `working_recipe`, `working_done` and `working_total`, `background_stopped` (someone pressed Stop on Home) and more |
| `GET /api/v1/settings` | The settings; of secrets only whether they are set |
| `GET /api/v1/waiting` | What needs your OK, with the whole suggestion (`?limit=`, at most 100; `?kind=`) |
| `GET /api/v1/history` | Changes to recipes and tags, without who did it (`?limit=`, `?since=`) |
| `GET /api/v1/` | What this key may do |
| `GET /api/v1/openapi.json` | An [OpenAPI](https://www.openapis.org) description of all of these, for tools that build a client from one. The same file is in this repo: [`companion/web/openapi.json`](companion/web/openapi.json) |

**Advanced options**, each off until you switch it on for that key:

| Switch | Address | What it starts |
|---|---|---|
| Check for recipes now | `POST /api/v1/check` | The normal check, without waiting for `POLL_SECONDS`. It does what Companion does by itself, so it can change recipes |
| Ask for suggestions | `POST /api/v1/suggest` with `{"recipe": "tomato-soup", "what": "steps"}` (or `names`, `easy`, `tags`) | The AI makes a suggestion, which waits for your OK |
| Say that the AI is paused | `POST /api/v1/ai` with `{"state": "paused"}`, `{"state": "failed"}`, `{"state": "back"}` or `{"state": "alive"}` | See [A program that pauses the AI](#a-program-that-pauses-the-ai) |
| Run tests | `POST /api/v1/tests` with `{"kind": "cleanup", "recipes": ["tomato-soup"]}` (or `tags`, `parse`; at most 10 recipes) | The same as the `eval` commands: a report, nothing is saved or changed. `level` (cleanup) and `parser` (parse) try another setting |
| Also from outside your home | | Otherwise a key only works on your home network. From outside only with https, through your reverse proxy |

- **No key can approve, reject, undo, restore or change a setting.** Those addresses do not exist for keys. A key is
  not a sign-in for the web page either.
- Removing a key or switching something off counts at once. History (Companion) shows who made or removed a key, its
  first use, and each suggestion and test it started.

## Ingredient ranges
Mealie stores one amount per ingredient, so a line like "4-5 cups water" cannot be saved as
a range. The `RANGES` setting decides what happens:

| `RANGES` | "4-5 cups water" becomes | "2-3 eggs" becomes |
|---|---|---|
| `text` (default) | left exactly as written, recipe tagged for review | left as written |
| `low` | 4 cups water | 2 eggs |
| `middle` | 4 1/2 cups water (rounded) | 3 eggs (rounded) |
| `middle-exact` | 4 1/2 cups water (not rounded) | 2 1/2 eggs |
| `high` | 5 cups water | 3 eggs |

With any setting except `text`, the note keeps what the recipe said (for example
"recipe says 4-5 cups"), and the recipe gets the **Needs review** tag so you can check it.

**Rounding (`middle`):** items without a unit (eggs, lemons) round to whole numbers; amounts
with a unit round to the nearest quarter (1/4 cup, 1/4 tsp), and to whole numbers from 10 up
(grams, ml). Halves round up. A rounded amount never falls outside the range.

**Limits:** when you scale a recipe in Mealie, the amount scales but the note does not.

## Ingredients under the steps, without AI
Mealie can show the ingredients of a step under that step, with amounts that change with the servings. With `LINK_STEPS=true` (Settings, Steps and
titles; off by default) Companion makes those links in new recipes, and in one it did before once you edit it, for the steps as they are. Not one word of a step changes. Plain rules, no AI.

- **Not certain? Then no link:** the rules are those of the [clearer steps](#step-clean-up-beta-ai-on). In 121 test recipes about half of the possible links were
  made (439 of 850) and none was wrong; four could be argued about. `Add the rest of the butter`, `mix everything` and `garnish with the herbs` get none.
- A link is for the whole ingredient. When a recipe keeps some of it back without saying so clearly ("swirl through a spoon"), the first step shows all of it.
- A recipe that has any link already is left alone completely. So is an ingredient that is still text.
- Only for recipes in English. It goes in the same change as the other measurements and step times: one undo takes all of them back, and after that Companion
  does not do it again. The dry run shows each link first ("Step 1, linked to: 2 cups flour").
- With clearer steps on, those come first, with their own links (`CLEANUP_LINKS`). While a suggestion waits for your OK, this waits too. The other way around: a step with links can't
  be split any more by a later suggestion for clearer steps.
- When you change the words of a step later, its links stay as they are.
- Older recipes: on the page Older recipes, or `measure <recipe-slug>`. A recipe that got its measurements or step times before is not looked at
  again on that page; the command does it.

## Step times
Mealie has a field for the time of a step and shows it with the step. With `STEP_TIMES=true` (Settings, Steps and titles; off by default)
Companion fills it in for new recipes, from the words of the step. Plain rules, no AI.

- **As Mealie's own import does it:** `Bake for 25 to 30 minutes` gets 25 minutes, the lower number. With more than one time it takes the
  one you would set a timer for: `Fry 5 minutes, then simmer 20 minutes` gets 20 minutes.
- `Bake 5 more minutes` gets 5 minutes, but a time that is only a part of the step is never filled in.
- **Not certain? Then no time.** `Bake 15 minutes, turn, bake 15 minutes more`, `5 minutes per side`, `every 10 minutes`, `overnight`.
- A time that is there already stays. When you change `25 minutes` in the text to `40 minutes`, a time Companion filled in goes along;
  one that you changed or took away yourself is left alone.
- Only for recipes in English. It goes in the same change as the other measurements, so one undo takes both back. The dry run shows it first.
- Older recipes: on the page Older recipes, or `measure <recipe-slug>`. A recipe that got its measurements before is not looked at
  again by itself; use the command for it.
- It needs a Mealie that has this field. On an older one nothing happens.

## The other measurements in brackets
Companion can put other sizes behind each measurement in a new recipe: the other system, a smaller unit or a bigger one.
It works both ways: a recipe in cups and °F gets metric, a recipe in grams and °C gets US. The original always stays, in
front. Companion does the math itself; no AI is needed. It is off until you say where (Settings, Measurements).

**Where to show it** (all off by default, any mix works):

| Setting | What you get |
|---|---|
| `MEASURE_STEPS=true` | In the steps: `Bake at 350°F (175°C) in a 9x13-inch (23x33 cm) pan` |
| `MEASURE_LINES=amount` | Under an ingredient, what it comes to: `(905 g)` under `2 pounds ground beef`, `(1.1 lb)` under `500 g flour` |
| `MEASURE_LINES=rule` | Under an ingredient, how to work it out: `(1 lb = 454 g)` |
| `MEASURE_LINES_ALWAYS=true` | Also under an ingredient that Mealie can convert itself (default `false`, see below) |
| `MEASURE_NOTE=true` | One note under the recipe with all ingredients: `2 pounds (905 g) ground beef` |

**What to add.** Each switch works on its own, for metric and US, and everything goes in one bracket:

| Setting | Default | What you get |
|---|---|---|
| `MEASURE_OTHER` | `true` | The other system: `2 lb (905 g)`, `500 g (1.1 lb)` |
| `MEASURE_ADD` | `both` | For the other system: `both` = whichever the recipe does not use; `metric` or `us` = only add that one |
| `MEASURE_SMALLER` | `false` | A smaller unit: `1.4 kg (1400 g)`, `1.5 l (1500 ml)`, `2 lb (32 oz)`, `1 quart (4 cups)` |
| `MEASURE_BIGGER` | `false` | A bigger unit: `1500 g (1.5 kg)`, `2000 ml (2 l)`, `32 oz (2 lb)`, `4 cups (1 quart)` |
| all three on | | `2 lb (32 oz / 905 g)`, `1.4 kg (1400 g / 3.1 lb)`, `1500 g (1.5 kg / 3.3 lb)` |
| `MEASURE_GRAMS` | `false` | What cups of a known food weigh: `2 cups (480 ml / about 250 g) flour`, see below |
| `MEASURE_WEIGHTS`, `MEASURE_VOLUMES`, `MEASURE_TEMPERATURES`, `MEASURE_LENGTHS` | `true` | Which measurements it is for |

- **Why under the ingredient, and not right behind the amount?** Mealie always shows amount, unit and food together, and the
  ingredient's note in small letters under it. Putting it in between would mean giving up the link to the food.
- **Most ingredients get no bracket, because Mealie can convert them.** Mealie has its own unit switch, for each browser. It works
  for a line with an amount and a unit that has a standard value in Mealie, as nearly all common units have. It leaves the note
  alone, so a bracket would say the same size twice. Then only units without a standard value get one. `MEASURE_LINES_ALWAYS=true`
  puts it under every ingredient. The steps and the note under the recipe always get theirs, and brackets that are there stay.
- **With `amount`, watch the servings.** It is in the ingredient's note, and Mealie does not recalculate notes: with twice the
  servings the line says 4 pounds, but still 905 g. Notes also go along to the shopping list. `rule` is always right.
- **Bigger and smaller only where people say it like that:** not `200 g (0.2 kg)` or `17 oz (1.1 lb)`, and no cups in spoons.
  Temperatures, lengths and pans only have the other system.
- With `rule` it is one line too: `(1 lb = 16 oz = 454 g)`.
- **Other switches later:** recipes that are done stay as they are. `measure <recipe-slug>` makes one again with the
  switches as they are now.
- It rounds as in a kitchen: ovens to 5 degrees, meat temperatures to 1 degree, pans to 1 cm.
- Only what lacks it gets it. `350°F (175°C)`, `1 cup (120 g) flour` or an ingredient with `900 g` in its name or note stays as it is.
  The same size is never there twice: `1 pound (16 ounces)` becomes `1 pound (16 ounces / 455 g)`.
- No second bracket next to one of the recipe's writer: `1 cup (8 oz) butter` becomes `1 cup (8 oz / 225 g) butter`. When what is in
  that bracket is not surely the same amount, as in `1 cup (from an 8 oz block) cheese` or `1 cup (2 sticks) butter`, nothing is added there.
  Only a bracket that is clearly about something else gets a neighbor: `4 cups (960 ml) (1 cup / 240 ml per person)`, one with only
  describing words, `1 cup (240 ml) (packed) sugar`, and a temperature for another pan or oven, `350°F (175°C) (375°F / 190°C for glass)`.
- When the two sizes do not match, as in `3 pounds (905 g)`, Companion updates only a bracket it wrote itself. Any other
  one stays, without a third size beside it: the dry run, `measure <recipe-slug>` or the log says so.
- **You change an amount later:** change only the size in front, `350°F (175°C)` to `375°F (175°C)`, and Companion corrects the bracket
  behind it: `375°F (190°C)`. Only a bracket it wrote itself and nobody changed since; what you typed stays. It works in the steps, the
  ingredients, the note and an easy copy, with the settings as they are now. The History shows it, and undo leaves your own edit in
  place. After that undo Companion does not correct brackets in that recipe again. This also goes for older recipes that
  you did with `measure <recipe-slug>` or on the page Older recipes: Companion looks every 10 minutes whether one of those was edited, and
  changes nothing else in them.
- Left alone too: teaspoons and tablespoons, and what is not certain (`350 degrees`
  without F or C, `9x13 pan` without inches). Cups become millilitres; grams are different for each food, see `MEASURE_GRAMS`.
- With step clean-up on, the brackets in the steps come after the new steps have your OK.
- Undo works, and a recipe you undid is not done again. An older recipe:
```bash
docker exec mealie-companion companion measure <recipe-slug>
```

### Cups to grams for known foods
`MEASURE_GRAMS=true` adds what a cup weighs, from a fixed table of common baking foods (flours, sugars, butter, oats, honey, milk and such). It needs
`MEASURE_LINES=amount` or `MEASURE_NOTE=true`, and `MEASURE_VOLUMES`. With `MEASURE_ADD=us` it does nothing.
- **A missing weight is better than a wrong one.** Only the whole name counts: `almond flour`, `peanut butter` or `rice vinegar` get nothing, and neither does
  a line with words such as `cooked`, `heaping` or `or milk`. Brown sugar only when the line says `packed`. A line that says a weight already gets nothing.
- It is always **about**: flour is counted as spooned in the cup and leveled (125 g). Dipping the cup in the flour gives more.
- Spoons get one from about 10 grams: `3 tablespoons (about 43 g) butter`. Only for ingredients with an amount, a unit and a food in Mealie, never in the steps.
- An ingredient that Mealie converts itself gets only the weight: `(about 250 g)`. As with `amount`, watch the servings.
- The AI does not get to see these weights as amounts of the recipe.

### Baker's percentages
`BAKERS_PERCENT=true` puts a note under bread and other doughs with yeast or sourdough starter: `Flour 100%, water 65%, salt 2%, yeast 1%.` All wheat, rye and
spelt flour together is 100%. It works without the other measurements, and does not depend on the servings.
- **Only when it is certain:** each flour and the water or milk need a weight, their own or one from the table above. A recipe with parts, a filling, a glaze or a
  topping gets nothing, and so does one with an ingredient that is only text, with a food that Companion does not know as part of a dough, with the same food
  twice, or a pizza or a dough that something is rolled up in.
- What else has no certain weight is left out and named: `Not counted: seeds.` Salt counts as 6 g for a teaspoon and dry yeast as 3 g. What came from
  cups or spoons says `about`. A sourdough starter has its own percentage and is not split.
- Change an amount later and the note follows. Undo works as for the other measurements.

## AI on or AI off
Companion runs **without an AI**: leave `AI_BASE_URL` and `AI_MODEL` empty. Parsing, the review tag, undo, health and alerts don't need it, but the features
marked "AI only" below do nothing. The settings pages carry the same labels, and say where something does nothing until an AI is set up.

"AI" here means **Companion's own AI**, unless the table says Mealie's: the AI provider set up in Mealie itself, which Mealie uses for the `openai` parser and for Import files.

| Feature | AI | What the AI adds |
|---|---|---|
| Parse new and older recipes, review tag, dry run | Better with AI | Mealie's AI reads the lines, with the parser `openai` |
| Let the AI find the food (`AI_FOODS`) | AI only | |
| Food list, creating and naming foods, New foods, Names of foods | No AI needed | |
| Guess for a food that is not found | Better with AI (`AI_FOODS`) | a word the spelling can't explain |
| Clearer steps, step names, section titles, links with new steps | AI only | |
| Links to the steps as they are, step times, titles | No AI needed | |
| Easy to follow copies | AI only | |
| Keep copy and original the same | Better with AI | new words for a reworded step |
| Other measurements, baker's percentages | No AI needed | |
| AI tags and categories, your own tags, "Try it on my recipes" | AI only | |
| Tidy tags (with `TIDY_WITHOUT_AI_TAGS` while AI tags is off) | No AI needed | |
| Sort existing tags and categories | Better with AI | names that are not the same word |
| Fill in the blanks | Better with AI | shop labels for unclear foods |
| Import files | AI only, **Mealie's** AI | reads the file |
| Waiting, History, undo, Older recipes, What's missing, Same foods, Same recipes, Repair an import, Source links, From the recipe's page, archive, backups | No AI needed | |
| A button in Mealie | AI only (without one the page only archives) | |

The AI-only features need an
OpenAI-compatible server, such as a local [Ollama](https://ollama.com). Set `AI_BASE_URL`
(for example `http://192.168.1.20:11434/v1`) and `AI_MODEL`.
`companion status` shows whether the AI can be reached.
On the web page (Settings, AI), "Show the models on this server" lists what the server offers, if it gives a list within 15 seconds.

Companion asks for answers in an exact form (a JSON schema). If a service refuses that, it asks for plain JSON, and else only in
words. The answer is always checked in the same strict way; one that does not fit is not used. `companion status` says which way is used.

`AI_EXTRA` (Settings, AI, Advanced options) is one JSON object that goes along with every question, for settings that only some services
know. Example: `{"reasoning_effort": "none"}` for no long thinking first. It can't hold what Companion sets itself (such as `model`,
`messages`, `response_format`, `max_tokens`, `stream`), and at most 2000 characters the way it is saved (a letter like é counts for 6).
**Never put a key or password in it**: it is shown on the page and in the history. What looks like one is refused.
If an answer was cut off, Companion asks once more without thinking: with `reasoning_effort` `none`, and without `reasoning` or `thinking` from
here. Other ways to switch thinking on, such as in `chat_template_kwargs`, stay as you wrote them. In `settings.yml` it needs quotes around it:
`AI_EXTRA: '{"reasoning_effort": "none"}'`.

`AI_TIMEOUT_SECONDS` (Settings, AI; default 180) is how long one whole answer may take, loading the model included. Give a slow computer more.

`AI_MAX_TOKENS` (Advanced options) is the room for one answer, in tokens, thinking included. 0, the default, leaves it to Companion: 600 to 4096, depending
on the question. Give it more when a model that thinks long gets cut off; question and answer together must fit in what the model can hold (its context).

`AI_CONTEXT` (same place) is for an **Ollama** server: how much the model can hold, in tokens, question and answer together (Ollama's `num_ctx`), for
example 16384. Ollama's OpenAI-style address has no place for it, so Companion then asks the same Ollama at its own address (`/api/chat`), with the same
form, checks and limits. 0, the default, leaves it to the server and changes nothing. More needs more memory, and Ollama loads the model again when the
number changes. Keep the AI address as it is, with `/v1` at the end: Companion looks once whether an Ollama answers there. For any other server
it is not used, and the settings page says so. When it is full, the answer counts as cut off. From `AI_EXTRA`, `reasoning_effort` becomes Ollama's `think`, and what you put in `options` goes along.

**When the AI is asleep or unreachable**, parsing goes on and only the AI work waits. The
container stays healthy. `AI_UNAVAILABLE` says what a new recipe does:

| Value | What happens |
|---|---|
| `wait-then-continue` (default) | Waits for the AI up to `AI_WAIT_HOURS` (default 6), then goes on without it |
| `wait` | Waits until the AI is back |
| `continue` | Goes on without the AI at once |

With `AI_CATCH_UP=true` (default), a recipe that went on without the AI gets its AI pass
once the AI is back. Alerts (if `NOTIFY_URL` is set): one when a recipe has waited `AI_ALERT_MINUTES`
(default 30; Settings, AI, Advanced options), and one when the AI is back. Nothing is sent for a short outage. Keep that
time shorter than `AI_WAIT_HOURS`: a recipe that went on without the AI does not wait any more.

**Is the AI there?** Every 5 minutes Companion asks the AI server for its list of models, for 5 seconds at most. That
loads no model and costs nothing, with a paid service too. Home and `ai` in the status go by it, and when the AI is back the
recipes that waited are done at once. It is a look, not a test: a server that answers it can still fail on a question.
- Companion does not look during a pause, after Stop on Home, while it is asking the AI something, or when nothing
  that asks the AI by itself is on.
- This is network traffic to that computer every 5 minutes. A computer that wakes for any traffic (not only for a
  Wake-on-LAN signal) can be kept awake by it.
- Some servers have no such list, or refuse it. Then Companion only knows how the AI is when a recipe needs it, as before, and
  Home says so.

**`AI enhanced` tag:** a recipe gets this tag when an AI change is written to it (such as
an applied clean-up, or a food chosen by the AI). Recipes the AI did not change get no tag. Rename it with `AI_TAG`,
or set `AI_TAG` empty for no tag. `undo` removes the tag again.

### If the AI runs on a PC
Companion can only use the AI while that computer is awake and answers. Home says "The AI is not answering" when it doesn't.

- **Best: turn off sleep** on that computer. The screen may still switch off.
- **Let it sleep? Use Wake-on-LAN.** Turn it on in the computer's BIOS/UEFI and in the network card's settings, and use a
  network cable: over Wi-Fi it often does not work. Companion does not send the wake signal itself. Another device on
  the same network has to, such as your server or router, for example on a schedule.
- **Give it a fixed address** in your router, so `AI_BASE_URL` stays right.
- **Let the AI listen on the network.** Ollama answers only its own computer until you set `OLLAMA_HOST=0.0.0.0` there. It
  has no password, so only do this on a home network you trust, and never open its port to the internet.
- **Start the AI program when the computer starts**, so it is back after an update or a power cut.

### A program that starts the AI when it is needed
Companion can call a program of your own when it needs the AI and the AI is away, and again when it is done. That program can wake the computer, start
or stop the AI, or rent a server: Home Assistant, Node-RED, n8n, a small script, a cloud function. Companion itself starts and stops nothing.
Settings, AI, Advanced options (Mealie admins only):

| Setting | Default | Meaning |
|---|---|---|
| `AI_HELPER_URL` | empty (off) | The address Companion calls, with `needed` or `done`. No names of recipes are sent. Kept as a secret |
| `AI_HELPER_KEY` | empty | Sent as `Authorization: Bearer`, if your helper asks for one |
| `AI_HELPER_DONE_MINUTES` | 10 | How long nothing waited and nothing was asked before `done` |

There is a button to send a test. When the helper is down, Companion goes on as without one. What is sent, a receiver in Python, and all other ways to
start, stop or pause an AI: [docs/API.md](docs/API.md#control-your-ai).

### A program that pauses the AI
Do you have a program or script that knows when the AI can't be used? Then it can tell Companion, whatever the reason and
whatever AI you use. Home then says calmly that the AI is paused, and why, instead of "The AI is not answering".

You need an access key with **Say that the AI is paused** on (Settings, Access keys, Advanced options). Make one just
for this. Your program sends `POST /api/v1/ai` with a `state`: `paused`, `failed` (it can't be started), `back`, or `alive`
(only that the program still runs). What to send and when, and examples in PowerShell and Python:
[docs/API.md](docs/API.md#a-helper-for-the-ai-computer).

| `reason` | Home says "The AI is paused: ..." |
|---|---|
| `in_use` | its computer is being used for something else |
| `overloaded` | it has too much to do |
| `low_memory` | there is not enough free memory for it |
| `too_hot` | its computer is too hot |
| `starting` | it is starting up |
| `updating` | it is being updated |
| `maintenance` | someone is working on it |
| `asleep` | its computer is asleep or off |
| `no_connection` | there is no connection to it |
| `schedule` | it is not used at this time of day |
| `save_energy` | to save energy |
| `limit` | its limit is used up for now |
| `by_hand` | someone paused it |

| `reason` with `failed` | Home says "A program says that the AI can't be started: ..." |
|---|---|
| `no_answer` | it was started but does not answer |
| `crashed` | it stops again right after it starts |
| `updating` | it is stuck in an update |
| `low_memory` | there is not enough free memory for it |
| `not_installed` | it is not installed, or can't be found |
| `no_connection` | there is no connection to its computer |

- Everyone who can open Companion sees the reason and the note on Home. They are only shown: they never change what
  Companion does.
- **A pause ends by itself**, so a program that crashed can't leave the AI paused for long. Send `paused` again before that
  to go on, for example every 5 minutes. A long pause that is stuck ends when you delete `ai_pause.json` in the data folder.
- **During a pause** Companion asks the AI nothing, and no alerts about it are sent. What needs the AI waits and goes on by itself
  afterwards, also what was cut off in the middle and a button you press on a page (for at most 12 hours, and not after a restart of
  Companion). New jobs of access keys are refused, unless they ask to wait. Ingredients are still read, and `AI_UNAVAILABLE` and
  `AI_WAIT_HOURS` count as always.
- **After `back`**, or when the pause ends, Companion tries the AI at once. If it doesn't answer, Home says so.
- **`failed`** is for a program that tried to start the AI and could not, for example because it is stuck in an update. Home says so,
  and so does the message "recipes wait for the AI" when that is sent. It holds nothing up and sends no message of its own. It ends
  with `back`, or by itself when Companion sees the AI answer. A list of models alone does not count while questions still fail.
- **When the last look found nobody**, suggestions and tests that need the AI are refused at once with `ai_away`.
- **A sign of life:** with `again_within` your program promises to speak again in time, whatever it says then. When it
  doesn't, Home says since when nothing was heard from it, and so does the message about waiting recipes. Send something
  without `again_within`, or remove its access key, to end that. A program that never sends it changes nothing.
- With more than one program, the last one to say something counts. Only `again_within` is kept for each access key.
- Companion does not come with such a program. Without one nothing changes.

### Step clean-up (beta, AI on)
The AI **suggests** clearer, better-ordered steps; nothing changes until you apply it.
With `CLEANUP=true`, the service asks for a suggestion on each new recipe after parsing
it; `show` lists the ones waiting for you. Without it, use `suggest` by hand.
A step fails the checks if it invents or changes an amount, time or temperature, drops
an ingredient, loses a "not" or "without" or puts it with something else ("Do not stir. Add the milk." into "Stir. Do not add the milk."), swaps times or temperatures, loses a small detail that matters ("room temperature butter", "beaten eggs", "gently stir", "cool completely", "in advance", "a little at a time"), makes a food-safety claim, or
can't keep step titles, ingredient links and timers. Such a step keeps the recipe's own words, together with the steps that belong to it, and all checks run
again on the whole. The Waiting page says which steps, and why, and with `CLEANUP_AUTO` such a suggestion waits for your OK. The whole suggestion is thrown away when that does not help,
when more than half of the recipe's steps would have to go back (steps that the AI joined count as one when only a small detail is lost), or when nothing better is left. A change that copies an amount from the ingredient list into a
step ("add 1 cup sugar" or "add a handful of sugar" for "add the sugar") is left out, and that step stays as it was: step text does not scale when you change
the servings in Mealie. The Waiting page says so. Foods that end up together with other foods than
before are shown as a warning.

**How much may change** (`CLEANUP_LEVEL`): `light` = only the wording, every step stays in its place; `normal` (the
default) = also the order, and joining or splitting where that clearly helps; `thorough` = split long steps and join
short ones wherever it reads better. The checks are the same for all three.

**Ingredients under the steps** (`CLEANUP_LINKS`, on by default): with the new steps, an ingredient gets a link to the step where it
goes in. Mealie shows it under that step, and its amount changes with the servings. The AI proposes the links and
plain rules check them; you see them under each suggested step ("New links") before you approve. No link when it is not
certain: two lines of the same food, an ingredient that is named in more than one step, a step that says "the mixture", a recipe with a step that
uses something Companion can't tell ("add the remaining ingredients", "sprinkle some on top", "garnish with the herbs"), a line
that is still text or whose note splits it ("plus more for dusting"), or any word around the name that Companion does not know to
be harmless ("half of the butter", "enough of the sugar"). "Add the dry ingredients" is fine when an earlier step named them
("whisk the flour, salt and baking powder"); a step that only says "mix the dry ingredients" gives no links for what can be dry,
such as flour, sugar, salt and nuts, but butter, eggs and milk can still have theirs. In such recipes, what is
only dusted or sprinkled on top gets no link either. So some steps that could have a link get none. Links that are there already are never changed. A step that gets only links is
a change of its own that you can switch off. A recipe whose steps are clear already gets no suggestion, so also no links.

**Leave clear steps alone** (`CLEANUP_KEEP_CLEAR`, on by default, under Advanced options): a step that is short and clear already ("Season with salt and
pepper.") keeps its own words, also when it moves. And in every step a choice or a swap stays word for word: "So now you want to go ahead and add in
the milk, cream or yogurt" can become "Add the milk, cream or yogurt", not "Add the yogurt or milk or cream". If that does not fit in the new sentence, the whole
old step stays. Plain rules decide this, not the AI, and only for English. When they are not certain that a step is clear, the AI may reword it. Clear steps that
the AI joins or splits, or that point at a step that moved ("the remaining sugar"), are not kept. Suggestions that wait already are not changed.

**Without asking** (`CLEANUP_AUTO`, off by default, only an admin can switch it on): new steps go on the recipe at once, but
only if there is nothing to check: no warning, no change left out because of an amount, and the AI says it added nothing. The others still wait for you.
So does one where the AI added something that matters without saying so, such as "discard the solids", "line the tin with paper liners", "wearing gloves" or a food such as wine or almonds, when nothing like it is anywhere in the recipe. The
Waiting page says what it added, and you can approve it as usual. It goes by a list of actions, things and foods in English, so it does not notice everything.
The checks catch wrong amounts, times and temperatures, not every odd sentence, so try it with your AI first. Each one can
be undone, and "Recipe done" messages tell you about them.
```bash
docker exec mealie-companion companion suggest <recipe-slug>   # ask; shows old and new steps
docker exec mealie-companion companion show                    # list waiting suggestions
docker exec mealie-companion companion apply <recipe-slug>     # write it (undo works)
docker exec mealie-companion companion reject <recipe-slug>    # drop it
docker exec mealie-companion companion eval cleanup /data/list.txt   # try many, change nothing
```
With `DRY_RUN=true`, `apply` only shows what it would do. On the Waiting page you can do one recipe for real.
With `DRY_RUN=true` and `CLEANUP=true`, the service still saves suggestions, so you can
try the AI before writing anything (`AI_DURING_DRY_RUN=false` turns that off). Once
`DRY_RUN` is off and the recipe is parsed for real, such a suggestion is checked again and stays
if it still fits. If someone edited the steps in between, the AI is asked again.
Read the "Check before approving" lines: for example, an amount or a time that now stands in another step than before.

### Step names (beta, AI on)
Mealie shows a step without a name as "Step: 8". With `STEP_NAMES` the AI **suggests** short names, like "Bake". The step
text never changes, and nothing changes in Mealie until you approve it on the Waiting page (undo works).

`STEP_NAMES`: `off` (default), `missing` = only steps without a real name (empty, "Step 1", "Method"), `all` = every step.
With `STEP_SECTIONS=true`, recipes with 6 or more steps and clear parts can also get section titles, such as "Dough".
Existing section titles are never changed. It works without `CLEANUP`. While new steps wait for your OK, the names come
after that. A name is left out if it is long, has a number in it, or uses a word the recipe does not say.

```bash
docker exec mealie-companion companion names suggest <recipe-slug>   # ask; shows the names
docker exec mealie-companion companion names show                    # list waiting ones
docker exec mealie-companion companion names apply <recipe-slug>     # write them (undo works)
docker exec mealie-companion companion names reject <recipe-slug>    # drop them
```

### Easy to follow (experimental, AI on)
A second copy of a recipe where every step is one thing to do, for reading while you cook. Switch it on with `EASY`.
**It is experimental: read a version before you approve it, and before you cook from it.**

- The AI cuts each old step into single actions. Companion checks amounts, times, temperatures, ingredients and warnings
  step by step, and asks again up to two times. A step that is still wrong keeps the recipe's own words, cut by plain
  rules where that is safe, and the card says which steps those are. The checks can't catch everything, for example a
  step that now says something slightly different.
- "Preheat the oven", "Take out: ..." and the "Prepare" section are put together by Companion. Lines such as "Chop the
  onion." come from the ingredient lines. The oven line never comes later than the recipe says, and there is none when
  the recipe has its own way ("30 minutes before the rise is over, heat the pot in the oven").
- A step that says "do not", "never", "without" and the like where the recipe does not, or no longer where it does, is refused. This is
  read in English only, and strictly: a good answer in quite other words can be refused too.
- An ingredient linked to a step goes under the line of the copy where it is used first, and again under "the rest of the butter".
  If no line surely says it, the copy shows it under none of them; it stays in the ingredient list.
- A warning with two parts ("Do not put water on an oil fire; cover it with a lid.") stays whole, in the recipe's words.
- **Only for recipes in English for now.** Other recipes get no easy version: the page says so when you ask for one, and
  older or new recipes in another language are skipped.
- If Mealie does not answer while the copy is made, Companion remembers that, finishes that copy when you approve
  again, and does not make a second one.
- Nothing happens in Mealie until you approve. Then Mealie duplicates the recipe (the picture comes along, comments
  don't), and the new steps, the tag and a marker go on the copy. **The original is not changed.** A cookbook shows all
  copies. Companion leaves its copies alone: no parsing, tags, clearer steps or new titles. Pictures and links in a step
  come along.
- Ask for a recipe on the page **Easy to follow**, or go through older ones 10 at a time. `EASY_FOR=new` also does every
  new recipe. Or use `easy suggest <slug>`, `easy show`, `easy apply`, `easy reject` and `easy list`.
- When a new copy lost a small detail ("beaten eggs", "sift", "just golden"), the Waiting page says so under “Check”. You decide: it is never refused for that.
- Undo on the History page removes a copy, but only while nobody has edited it.
- `EASY_STYLE=adhd` ("ADHD Friendly") uses as few words as possible: "Pour into pan and bake 25-30 minutes, until golden."
  Small things that belong together are one step, and "the", explanations and small talk go. Amounts, times,
  temperatures, warnings and the sign that something is done stay. Plain rules cut and shorten the steps; the AI may
  make a line shorter still, and its line is only used when nothing that counts is lost. It is a style, not something
  tested to help.
- `EASY_TIMES=true` puts a line above the first step of a new copy: "Whole recipe: about 1 hour 30 minutes, hands-on about 25
  minutes". The total is the recipe's own total time, or else what the AI said when it chose the tags, checked against
  the steps: never less than their times one after the other (the longer end of "20 to 25 minutes"), and rounded up. The hands-on time comes from the tags only. When a wait has no time ("rise until doubled") and the recipe gives no
  total, there is no line. A wait in words ("a couple of hours", "until tomorrow") counts as a wait without a time.
- `EASY_BREAKS=true` shows where you can take a long break. "You can stop here and go on later" stands above a step when the recipe itself says
  that it can be made ahead (in a step with no cooking in it), or lets something wait overnight or 4 hours or more in the fridge or freezer.
  Without the fridge it is only for dough and for dry beans, grains, nuts or fruit that soak, and never when a step up to there names meat, fish,
  eggs or dairy. Companion must understand every word of the step, and of what comes after it until the wait is clearly over: one it does not
  know means no line. There is none either when an earlier step says that something is on the stove, under the grill or in hot oil. So these
  lines are rare. How long it keeps is what the step says, Companion adds nothing. Plain rules, no AI, and they can miss something: the
  recipe goes first, and look that nothing is still on the stove. Short breaks ("sit down while it bakes") are not shown: a recipe often does not say what is on the stove.
- `EASY_WORDS=true` explains cooking words. The first step of a new copy that uses one gets a line above it, such as "Simmer: small bubbles, not a
  full boil"; later steps do not repeat it. The 40 words are a fixed list in Companion, no AI, and at most two are explained above one step. A word that can
  mean something else there gets no line ("fold the towel", "reduce the heat", "do not simmer"), and neither does one that the step explains itself.
  The explanation is a general one: what the recipe says goes first. Copies you already have get no lines.
- `EASY_CHECK` (on) puts one line above the first step of a new copy that has a time and a sign, such as "Bake 25 minutes, until golden": "Check both before
  you go on: the time, and what comes after “until”". It is a reminder, not a check that food is safe. Copies you already have do not get it.
- When a step or the total time is changed later, by you or by syncing, these lines are looked at again. One that no longer fits is
  taken off, on the card of that change or on a card of its own ("Lines that do not fit any more"), with the same
  **Approve** (or `auto`) as any change to the copy. **Keep these lines** leaves them, and Companion asks again when that step changes. Until then the old line stays, and with `EASY_SYNC=off` nobody looks. A line you wrote or changed yourself is never
  touched, and one you took off stays off.
  The line about a cooking word moves along to the step that uses the word first.
- `EASY_NAME`, `EASY_TAG` and `EASY_COOKBOOK` change the name, tag and cookbook.
- Where a step happens at the same time as another thing, it says what with: "At the same time (while the rice cooks):
  chop the onion."
- For a new recipe the version is made last, after clearer steps, step names and the other measurements, so that the
  copy has them. If Companion itself changes the steps while a version waits, the AI makes it again, and the card says
  so until then. If you edit the recipe yourself, the version is outdated: press **Suggest again**.
- A small AI model can still write steps a cook would find clumsy. If nothing it wrote passes the checks and the rules can't
  cut the steps either, there is no version.

**When you edit one of the two in Mealie** (`EASY_SYNC`, Settings, Easy to follow; experimental)
- **What counts:** an ingredient added, removed or with another amount or unit; a step added, removed or moved; another
  amount, time or temperature, or a changed, added or removed **warning** in a step. Wording, names, tags, pictures and
  Companion's own changes don't. A change to a way of preparing alone ("chop" to "slice") is wording too, so make it in
  both yourself.
- A warning is a sentence with words such as "do not", "never", "careful", "hot", "burn", "gloves", "allergy",
  "contains", "at least" or "must" (also the German ones). `auto` always asks about it,
  also when the warning stayed the same but the AI has to write that step again (there "without" and "avoid" count too). A warning changed in the copy
  you put into the original by hand. The list is short: a warning in other words is not noticed.
- `ask` (the default): the change shows on the Waiting page ("Flour: 2 cups -> 3 cups") with what the other recipe would
  look like. Press **Approve** or **Leave them different**. `off`: nothing.
- **Every change is on its own:** another oven temperature in the copy and more flour in the original are two cards, two
  messages, two answers and two entries under History, in any order. One change is one value or one ingredient, with both
  of its sizes and every place that clearly says the same. Steps added, removed, moved or rewritten stay together as one.
  A newer edit of the same thing replaces only its own card. More than 3 changes at once are told in one message.
- You changed only the first size and the bracket behind it is one Companion wrote (Settings, Measurements)? Companion corrects the
  bracket first, in the recipe you edited, and then offers the change as one: `350°F (175°C) -> 375°F (190°C)`. In a dry run, or when
  the bracket is not surely Companion's, you still change the other size by hand.
- **To the copy:** the ingredients are taken over, and a changed amount, time or temperature is put into the copy's own
  step, so your own wording there stays. Only a new, moved or rewritten step, or a value without a clear place in the
  copy, is made again by the AI, with the same checks.
- **To the original:** there is no AI. A changed amount, time or temperature is replaced in the step it came from, only
  when the old value is there exactly once. Added, removed or moved steps, and anything unclear, you change by hand, then
  press **Done, I changed it**.
- The same thing changed in both: one card, and you pick which change goes over. Undo on the History page takes back one
  change, the newest of a recipe first, and does not ask again. If the original is deleted, the copy stays.
- `auto` (under Advanced options, admins only) writes without asking. **It changes recipes that nobody looked at.** It
  only does so while Companion has a Mealie backup from the last 24 hours that it made and saw (`MEALIE_BACKUP=daily`;
  the web page switches that on with it), and asks otherwise. `EASY_SYNC_WHERE` says where it may write: `both` (the
  default: **an edit in the copy changes your original recipe too**), `to-copy` or `to-original`; the other way then
  still asks. When the same thing was changed in both, it always asks.
- **Start with `ask`.** When its suggestions have been right for a while, try `auto`. With `to-copy` it leaves your
  original alone.
- `auto` also asks, and says why, when it is not certain what goes over: a step that was rewritten, split or joined, two
  lines of the same ingredient, a unit it does not know, a step that still names an old or removed ingredient, your own
  words in a step of the copy that would be written anew, or the leave-alone tag on either recipe. It asks only about that
  change; the others go over.
- Commands: `easy sync [slug]` shows what differs; `easy sync apply <slug> [number]` (`--to copy` or `--to original` when
  the same thing was changed in both) and `easy sync leave <slug> [number]`. The number says which change, when more than
  one waits.

### Title clean-up (beta, no AI needed)
Imported recipes often carry filler words: "Rhubarb Blueberry Basil Mocktail Recipe". List the words in
`TITLE_REMOVE_WORDS`, with commas (for example `Recipe, Easy, The Best, Homemade`), and Companion takes them out of the
names of new recipes. Plain rules, no AI. Empty (the default) = off.

**A new name also means a new web address.** Mealie makes a recipe's address from its name, also when you change the name
in Mealie yourself:

| | Name | End of the address |
|---|---|---|
| Before | Easy Pancakes Recipe | `/r/easy-pancakes-recipe` |
| After | Pancakes | `/r/pancakes` |

- Links saved outside Mealie (browser bookmarks, links you sent to someone) still have the old address and stop working.
- It is still the same recipe in Mealie, so you find and open it there as before.
- Mealie has no second address or forwarding for a recipe. Companion does remember the old one, so its own history and
  `undo` keep working.
- New recipes are renamed soon after they are added (`auto`) or when you approve the new name (`ask`), usually before
  anyone saved a link. An older recipe only changes when you run `titles apply` for it.

The rules:

- Whole words only; capitals don't matter. "Easy-Peel Eggs" and "Best-Ever Brownies" stay.
- `TITLE_REMOVE_WHERE`: `ends` (default) = only at the start or the end of the name; `anywhere` = also in the middle.
- "Recipe" at the start only goes in "Recipe: ...", "Recipe - ..." or "Recipe for ...", so "Recipe Box Cookies" stays.
- A word that is part of a sentence stays: "Easy as Pie", "So Easy Pancakes", "Grandma's Recipe". When in doubt, the
  name is not changed.
- A name is left as it is when too little would remain, or another recipe already has the new name.
- `TITLE_TIDY=true` (off by default; works with or without the words above) also fixes names that are clearly odd:

  | Before | After |
  |---|---|
  | `GRANDMA'S BEST BBQ RIBS` | `Grandma's Best BBQ Ribs` |
  | `chicken with rice` | `Chicken with Rice` |
  | `Mac &amp; Cheese  -` | `Mac & Cheese` |
  | `Best Pie Ever!!!` | `Best Pie Ever!` |

  A name that has both capitals and small letters keeps them all ("iPhone Cake"), and a short one that may be an abbreviation
  ("BLT") stays. So does a name where the rules aren't certain, such as a German one. No word is ever dropped. If only capitals
  change, the address stays the same. Each name gets one suggestion for everything together.
- `TITLE_APPLY`: `ask` (default) = the new name waits on the Waiting page; `auto` = new recipes get it without asking
  (never in a dry run). Undo puts the old name back, and with it the old address.

```bash
docker exec mealie-companion companion titles check                  # what would change, older recipes too
docker exec mealie-companion companion titles apply <recipe-slug>    # change one (undo works)
docker exec mealie-companion companion titles reject <recipe-slug>   # keep its name
```

### AI tags and categories (beta, AI on)
With `AI_TAGS=true`, the AI gives each new recipe a category (the course: Main, Dessert,
Drink ...) and a few tags (holiday, season, cuisine, diet, effort, main ingredient,
occasion, kind of drink). It picks from a word list, so you don't end up with "Dessert",
"Desserts" and "dessert".

What the checks make sure of, whatever the AI says: only names from the list, spelled as
there; at most `max_categories` courses and `max_tags` new tags; one name per `one_of`
group; nothing from `never` or `remove`; nothing the recipe already has. They are written
in one change together with the `AI enhanced` tag, so `undo <slug>` takes them all off
again. Tags or categories on the list that Mealie doesn't have yet are created. In a dry
run, or with `write: suggest` in `tags.yml`, they are saved as a suggestion instead:

```bash
docker exec mealie-companion companion tags suggest <slug>   # ask now, for any recipe
docker exec mealie-companion companion tags show [<slug>]    # what is waiting
docker exec mealie-companion companion tags apply <slug>     # write it (undo works)
docker exec mealie-companion companion tags reject <slug>    # drop it; not asked again
```

**Try it first:** this asks the AI about recipes you already have and shows what each would
get. It saves nothing and changes nothing in Mealie:
```bash
docker exec mealie-companion companion eval tags                  # the newest 30 recipes
docker exec mealie-companion companion eval tags /data/list.txt   # your own list, one slug per line
```
A full report goes in the `eval` folder in the data folder.

**New names:** when nothing on the list fits, the AI may ask for a new tag or category (at
most 2 per recipe). With `new_names: approve` (default) it goes on a waiting list and
nothing is created; a different spelling of a list name or a piece of the recipe's title is
never asked for.

```bash
docker exec mealie-companion companion tags approve                 # list waiting names
docker exec mealie-companion companion tags approve Brunch Drinks   # OK one
docker exec mealie-companion companion tags reject Brunch Drinks    # never use it
```

**Approve** adds the name to `tags.yml` (a tag goes in the `approved` group, a category in
`categories`) and to every recipe that wanted it, in one change each (undo works). A recipe
with a tag suggestion waiting, or with `write: suggest`, gets it in its suggestion instead.
Recipes that were deleted, already have it, or already have `max_categories` courses are
skipped. **Reject** puts the name on `never`, so the AI won't use or ask for it again;
nothing changes in Mealie. In a dry run, `approve` only shows what it would do.

The word list and all tag options are in **`tags.yml`** in the data folder (on Unraid:
`/mnt/user/appdata/mealie-companion/tags.yml`). Companion writes it with defaults the first
time; every option has a comment above it.

**On the web page**, all of this is under **Tags**:
- **Options:** AI tags on or off, tidying, new names and the limits.
- **Tag list:** switch tags off that you never want. Recipes that have them keep them.
- **Your own tags:** a name, plus "When does it fit?" in your own words for the AI. Choose for each tag: the AI
  adds it, the AI asks first (a suggestion waits for your OK), or only by hand (Companion never adds,
  merges or removes it). You can also say what it is not for: with "Not desserts" it never goes on a dessert.
  "Try it on my recipes" is only a test: it shows which of your 10 newest recipes would get it, and changes
  nothing.
- **Tidy old tags:** let the AI sort the tags already in Mealie, and check its list.

**Diet and allergy tags of your own** ("Nut Free", "Keto"): Companion can only check Vegetarian, Vegan, Gluten
Free, Dairy Free and Alcohol Free against the ingredients. Any other name like that is never added without
your OK for each recipe. The AI can be wrong: do not rely on such a tag for an allergy.

**Or in the file:** open `tags.yml` in any text editor and add a name to a group:
```yaml
tags:
  holiday: ["Christmas", "Easter", "Remembrance Day"]   # added at the end
  family: ["Grandma's", "Sunday Dinner"]                # a new group of your own
```
Keep the quotes and commas. Group names are only for you; any name you add can be used.
To add a **category**, add it to `categories:`. To stop the AI using or suggesting a name,
put it in `never:`. `companion status` shows whether the file reads correctly and names
any mistake; a file with a mistake is never overwritten.

**Drinks** have one category, `Drink`, and a `drink` tag group with two sides:
- alcohol: `Alcoholic`, `Alcohol Free` or `Alcohol Optional` (made either way); a recipe
  gets at most one of these (`one_of`)
- crafted: `Cocktail` (with alcohol), `Mocktail` (without) or `Craft Soda`; a plain drink
  gets none of them

**Diet tags are a search help, not allergy advice.** `Gluten Free`, `Dairy Free`, `Vegetarian`,
`Vegan` and `Alcohol Free` are the AI's pick, but Companion takes one back when an ingredient or
step doesn't fit it, or might not (broth, oats, a mix), and also when it doesn't know every word of
an ingredient's name (a brand, another language). So expect a missing tag now and then. Other
"... Free" tags, such as Nut Free, are never added. It compares words and can't read product labels,
so always check the ingredients yourself.

**Fast can mean two things:** ready soon, or little work and then waiting. The AI estimates the
times, Companion checks them against the times written in the steps, and these tags follow:

| Tag | When | For example |
|---|---|---|
| `Quick` | ready within `quick_minutes` (30), waiting included | an omelette |
| `Quick Prep` | at most `quick_prep_minutes` (15) of work, then it cooks, chills or rises by itself | overnight oats, slow cooker, no-knead bread |
| `Overnight` | has to sit overnight, or 6 hours or more | overnight oats, a long marinade |
| `Easy` | the AI's pick, but never with more than `easy_minutes` (30) of work or `easy_ingredients` (10) | |
| `Weeknight` | the AI's pick, but never with more than `weeknight_minutes` (45) on the evening itself; what you did the day before, or slow-cooker hours, don't count; only with the course Main, Soup or Salad | |
| `Make Ahead` | the AI's pick, but only when the recipe says it can be made or stored ahead, sits overnight, or chills 2 hours or more | overnight oats |

Change the numbers in `tags.yml`. To never get one of these tags, put it in `never:`.

**Similar is not the same.** Names in one `separate:` group are never merged into each
other, whatever the AI thinks (Cocktail stays apart from Drink). `meanings:` gives the AI a
short meaning for names it could mix up. Add your own lines to both:
```yaml
meanings:
  "Shrub": "a vinegar-based drink syrup"
separate:
  - ["Drink", "Cocktail", "Mocktail", "Craft Soda"]
  - ["Dessert", "Cookies"]          # a line of your own
```

| Option in `tags.yml` | Default | What it does |
|---|---|---|
| `max_categories` | `2` | Most categories per recipe |
| `holidays_as_categories`, `cuisine_as_categories` | `false` | Also use those tags as categories |
| `max_tags` | `6` | Most tags the AI adds to one recipe |
| `quick_minutes`, `quick_prep_minutes`, `easy_minutes`, `easy_ingredients`, `weeknight_minutes` | `30`, `15`, `30`, `10`, `45` | Limits for the tags about time (above) |
| `new_names` | `approve` | When nothing fits: `approve` (you OK each new name), `auto`, or `never` |
| `new_names_per_day` | `3` | Cap for `auto` |
| `write` | `direct` | `direct` (undo works), `suggest` (wait for apply), or `follow-cleanup` |
| `existing_recipes` | `command` | Tidying recipes you already have: `command` (when you run `tags tidy`), `auto` (the service, a few per check) or `never` |

**Tidying the tags you already have:** run
```bash
docker exec mealie-companion companion tags sort
```
The AI sorts your existing tags once into keep, merge ("Drinks" into "Drink") and remove
(junk from recipe websites, like "Recipe"). It sorts your existing **categories** at the
same time, because categories here mean only the course: a category with the same meaning
as a course is merged ("Beverages" into "Drink"), one that is a narrower kind becomes a tag
and its recipes get the course ("Cocktail" becomes a tag, recipes get "Drink"), a missing
course is kept, and junk is removed. Names that only differ in spelling from the
word list are merged without asking the AI. A tag the AI is unsure about, or answers for
in a way that breaks the rules, is left alone and listed. The result goes into `tags.yml`
as a proposal (`sorting: proposed`); **nothing in Mealie changes**. Read `keep`, `merge`,
`remove` and the `category_` lines, fix anything, then change it to `sorting: reviewed` (or do all of it on
the page Tags, Tidy old tags). **Without an AI** the same command and page work by the rules only: other spellings of a name on the word list, of one of your categories, or of
each other are joined. Every other tag is listed as "Not sorted" and stays as it is, unless you choose to merge it or take it off. Nothing is guessed. What you
chose before stays. When an AI is set up but away, nothing is sorted until it is back. To sort again after
that, run `tags sort --again`. Then the setting `TAG_CLEANUP` decides how far
tidying goes:

| `TAG_CLEANUP` | What happens |
|---|---|
| `off` | No tidying |
| `recipes` | Junk tags come off each recipe and duplicates are swapped (undo works); nothing is deleted from Mealie |
| `approve` (default) | As `recipes`; tags left on no recipe wait for your OK to be deleted |
| `auto` | As `recipes`, and empty junk tags are deleted from Mealie by Companion (logged) |

With `AI_TAGS=true` and `DRY_RUN=false`, the service tidies each new recipe once, just before
the AI tags it. Without the AI's tags it does so only with `TIDY_WITHOUT_AI_TAGS=true` (Tags, Options, "Tidy tags also when AI tags
is off"; off by default): the same tidying by the same checked list, and `TAG_CLEANUP` counts the same. Old categories are sorted the same way, and a tag with the name of a course
("Drink") becomes that category. Only names on your reviewed lists, or another spelling of a
name on them, are touched; anything else stays.

**Recipes you already have** wait for you by default (`existing_recipes: command`):
```bash
docker exec mealie-companion companion tags tidy                # show every change, do nothing
docker exec mealie-companion companion tags tidy --apply        # do it (undo works per recipe)
docker exec mealie-companion companion tags tidy <slug> --apply # one recipe
```
A recipe you `undo` is left alone after that, unless you name it.

**Unused tags** (on your lists, and on no recipe any more) wait for your OK. Each one is
checked again just before it is deleted:
```bash
docker exec mealie-companion companion tags approve             # list what is waiting
docker exec mealie-companion companion tags approve --deletes   # delete them all from Mealie
docker exec mealie-companion companion tags approve Coal        # delete one
docker exec mealie-companion companion tags reject Coal         # keep it, don't ask again
```
If you later `undo` a recipe that had a deleted tag, Companion makes the tag again. Before you
approve, check that no Mealie cookbook or meal plan rule filters on an old tag: Companion
does not look at those.

## What is waiting, and what was changed
**On the web page**, open **Waiting** (the number in the menu is how many things need your OK):
- **Foods not found:** a word in an ingredient line that Mealie does not know, with a guess of what was meant. See "A food that is not found" under [Parsing](#parsing).
- **Step suggestions:** the steps now and the suggested ones, side by side, and what the AI added. Switch off a change to keep that part word
  for word as it is now; what was split, joined or moved together is one change. The rest goes through the same checks again,
  and if it doesn't work without a change you switched off, nothing is written and the page says which one.
- **Easy to follow:** the old steps next to the new ones, with what to check.
- **Easy copies:** what was changed in a recipe or in its easy copy, and how the other one would become.
- **Step names:** for each step the old name, the suggested one and the start of the step. Switch off the names you don't want.
- **Titles:** the name now and the suggested one.
- **Tag suggestions:** switch off the tags you don't want, then **Approve** adds the rest. The diet and alcohol checks run once more on the recipe
  as it is now: "Vegan" is refused when someone added bacon meanwhile, and so is a name you put on "never" since.
- **New names:** choose which recipes get the new tag or category. With none, it only goes on your list.
- **Unused tags:** delete them from Mealie, or keep them.
- **Suggest again** lets the AI look at the recipe once more; the new suggestion replaces the old one. Use it when you
  edited the recipe in Mealie after the AI looked: Companion then refuses the old suggestion, so your edit is safe.
- **Many at once:** by default only for deleting unused tags. `APPROVE_ALL` (Settings, General; only Mealie admins) can be `off`,
  `unused-tags` or `everything` (but Easy to follow versions and changes of easy copies are always read one by one). It always asks if you are sure.

In a dry run, Approve only shows what would happen. Clearer steps can be written for one recipe with **Do this one for real**, with a
question first.

**History** shows everything Companion changed, newest first, and who did it: a person, Companion itself or a
command (changes from before this was stored say nothing). Filter by kind, or find a recipe, a tag or a person:
- **What changed** opens the steps or ingredients before and after.
- **Undo** takes back the newest change to a recipe; after that you can undo the one before it. It asks first.
- **Put back** takes back the last undo, as long as nobody changed the recipe after it.
- If someone edited the recipe in Mealie since, it asks once more and says what would be lost.
- Undo is real, also in a dry run and while Companion has stopped changing recipes: it is the way back.
- **Undo is possible for 30 days** (`UNDO_DAYS`, Settings, General; 0 = forever). After that the old version of the
  recipe is thrown away, but the change stays in the history. Count on 25 to 75 MB for 1000 recipes; the page says how
  much it is now and warns above 180 days. While writing is stopped, nothing is thrown away.
- **Companion** in the filters shows changes to the settings, the tag list and people, with who made them. People only
  see what they may change themselves; changes to people, messages and the web page are for admins. Secrets are never
  in it. Settings changed by hand in the file show too; changes by hand in `tags.yml` don't.
- **Download as a file**, at the bottom: every entry that matches the filter and the search, also those not on screen.
  **CSV** opens in a spreadsheet; **JSON** has the steps and ingredients before and after too. It needs the same
  permission as the page, holds no passwords or tokens, and changes nothing. It does hold the names of your recipes and
  of who did what, so share it with care. Text that a spreadsheet would run as a formula gets a `'` in front.

Or use the commands, which do the same:
```bash
docker exec mealie-companion companion waiting              # everything that needs your OK
docker exec mealie-companion companion history              # the last 20 changes, newest first
docker exec mealie-companion companion history <slug>       # one recipe
docker exec mealie-companion companion history --limit 100  # further back
```
`waiting` puts clean-up suggestions, tag suggestions, new names and unused tags in one list,
each with the command to say yes or no. `history` shows every recipe change, with the tags it
put on or took off, and other events such as a tag deleted from Mealie. Where a line ends with
`undo <slug>`, that command takes back that change. `waiting` and `history` only read Companion's own files, so
they change nothing and work while Mealie is down. Times are in the container's time zone (`TZ`).

## Commands
Run them in the container: `docker exec mealie-companion companion <command>` (use your container's name).

| Command | What it does |
|---|---|
| `status` | How Companion is doing |
| `dry-run <recipe-slug>` | Shows what one recipe would become. Changes nothing |
| `process <recipe-slug>` | Does one recipe now, even if it was done before. In a dry run it only shows it; `--for-real` writes this one |
| `measure <recipe-slug>` | Adds the other measurements and the step times to one recipe, by your settings. `--for-real` as above |
| `undo <recipe-slug>` | Takes back the latest change; again: the one before. `--force`: also if someone edited it since. `--back`: takes back the last undo |
| `eval parse /data/list.txt` | Tries a list of recipes (one slug per line) and writes a report. Changes nothing |
| `set-cutoff` | Chooses which recipes count as new. `set-cutoff --help` shows how |
| `resume` | Lets Companion write again after it stopped itself. Check the recipe it names first |
| `server` | Which Mealie Companion works for. `server same` or `server new` answers the question after a changed address |
| `history`, `waiting`, `config`, `backup`, `test-notify` | See `companion <command> --help` |

**When writing stops:** after each save, Companion compares Mealie's answer with what it sent. If they differ, it stops
changing recipes and says so on Home. Look at that recipe, undo it if needed, then run `resume`.

**When the disk is full** (or the data folder can't be written): Companion changes nothing in Mealie, because it could not keep what is needed
to undo it. Home, `status`, the health check and an alert say so (`status` and the health check notice it within a few minutes). New recipes wait and lose no try; it goes on by itself when there is
room. If only one file or folder can't be used, only what needs it waits. Versions before this one skipped a new recipe after three such errors, with "No space left on device" or
"Permission denied" as the reason on Home and in `status`. Companion does not try those again by itself: run `process <recipe-slug>`, or edit the recipe in Mealie.
If `easy-pairs.json` or `easy-making.json` (which recipes have an easy copy) can't be read, only Easy to follow waits, and a recipe that may be such a copy; other new recipes go on.

## What Mealie does itself
Companion adds to Mealie and does not replace it:

| | Mealie | Companion |
|---|---|---|
| Ingredients | has the parsers; you start them for a recipe | starts Mealie's own parser for every new recipe; lines that are parsed already stay as they are |
| Steps | "Enrich" can add headings, times and ingredient links during an import | suggests clearer wording, and keeps headings, times and links |
| Tags | Import with AI can match tags the recipe itself names | picks from your list for every new recipe, and never adds a tag twice |
| Tidying | merges foods and units; tags by hand | merges and removes junk tags, after you checked the list |

Both can be on at the same time.

## Notifications
Set `NOTIFY_URL` to get messages: ntfy (`ntfys://ntfy.sh/your-topic`), a webhook
(`https://...`), or any [Apprise](https://github.com/caronc/apprise) URL.
Several places at once: put the addresses behind each other with a space between them, at most 5. A message counts as sent when it arrived at
one of them; where it did not arrive is in the log. `test-notify` tries each one and says which work.
Problems to one place and news to a quieter one: put `problems=` or `news=` right before an address, for example
`problems=ntfys://ntfy.sh/loud-topic news=ntfys://ntfy.sh/quiet-topic`. Problems are errors, warnings and "resolved"; news is what waits
for you, activity and the summary. One message with both goes to problems. An address with nothing before it gets everything, and
`NOTIFY_LEVEL` still decides what is sent at all.
A message about one recipe has a link to it in Mealie, when Companion knows an address for people (`MEALIE_LINK` or `MEALIE_LINK_HOME`).
Errors (wrong token, Mealie down for a while, self-test failing, writing stopped) always go
out, with a message when they are fixed. `NOTIFY_LEVEL` adds more:

| Level | Adds |
|---|---|
| `problems` | nothing more: errors only |
| `warnings` (default) | recipe skipped, untested Mealie version, recipes waiting for the AI, AI back, too many wrong passwords on the web page |
| `review` | recipe tagged "Needs review", clean-up suggestion waiting for you, new or unused tags waiting for you (or deleted) |
| `activity` | every recipe parsed, new foods created |

Each event also has its own switch, `auto` (follows the level), `on` or `off`:
`NOTIFY_VERSION`, `NOTIFY_SKIPPED`, `NOTIFY_AI`, `NOTIFY_SIGNIN`, `NOTIFY_REVIEW`, `NOTIFY_SUGGESTION`,
`NOTIFY_TAGS`, `NOTIFY_PROCESSED`, `NOTIFY_FOODS`. For example, `NOTIFY_LEVEL=warnings` with
`NOTIFY_REVIEW=on` tells you only about recipes that need a look.

Review and activity messages come as one message per check (`NOTIFY_GROUPING=per-check`,
default) or one per recipe (`per-recipe`). `NOTIFY_SUMMARY=true` sends a daily summary at
`NOTIFY_SUMMARY_TIME` (default `08:00`, in the container's time zone `TZ`, which Unraid
sets; UTC if it is unset). On ntfy, errors are urgent, warnings and review normal, activity
and the summary low priority.

### Which address
Put one of these in `NOTIFY_URL` (Settings, Notifications). Words in capitals are yours to fill in. These are checked with a stand-in on
the same computer (what would be sent, and to where), **not with a real account**: run `test-notify` once you have set yours.

| Service | Address | Where to get the parts |
|---|---|---|
| Discord | `discord://WEBHOOK_ID/WEBHOOK_TOKEN` | Channel settings, Integrations, Webhooks. The two parts at the end of the webhook's address |
| Telegram | `tgram://BOT_TOKEN/CHAT_ID` | The token from @BotFather. Send your bot a message, then open `https://api.telegram.org/botBOT_TOKEN/getUpdates` for the chat id |
| Gotify | `gotifys://HOST/APP_TOKEN` (`gotify://` for http) | Gotify, Apps, Create application |
| Pushover | `pover://USER_KEY@APP_TOKEN` | Your user key on pushover.net, and an application you create there. Paid after a trial and not tested by us: testers are welcome, please say so in [issue 13](https://github.com/tinkerhound/Mealie-Companion/issues/13) |
| Matrix | `matrixs://USER:PASSWORD@HOST/%23ROOM` (`matrix://` for http) | An account for the messages and its room. `%23` stands for `#` |
| Slack | `slack://A/B/C` | Create an incoming webhook: the three parts after `/services/` |
| Email | `mailtos://USER:PASSWORD@DOMAIN?to=YOU@example.com` | For Gmail an app password. Another server: add `&smtp=HOST` |
| Home Assistant | `hassio://HOST:8123/TOKEN` (`hassios://` for https) | Your profile, Security, Long-lived access tokens |

A message that is too long for a service (Discord 2000 letters, Telegram 4096, Pushover 1024) is sent in parts. To have it cut off
instead, put `?overflow=truncate` behind the address (the link at the end is then lost).

**Unraid's own notifications:** Unraid takes them only from the server itself, so no address works for it. A script for the User Scripts
plugin (schedule `*/10 * * * *`) says when Companion is not healthy, and when it is again. It covers problems only, not recipes that wait:
```bash
#!/bin/bash
state=$(docker inspect --format '{{.State.Health.Status}}' Mealie-Companion 2>/dev/null || echo missing)
seen=/tmp/mealie-companion.health
before=$(cat "$seen" 2>/dev/null || echo healthy)
notify=/usr/local/emhttp/webGui/scripts/notify
case "$state" in
  healthy) [ "$before" = healthy ] || "$notify" -s "Mealie Companion" -d "Working again" -i normal ;;
  starting) exit 0 ;;
  *) [ "$before" != healthy ] || "$notify" -s "Mealie Companion" -d "Not healthy: see its log or Home" -i warning ;;
esac
echo "$state" > "$seen"
```

### Messages for each person
Everyone with access to Companion can also get messages on their own phone: open the menu under
your name and choose **My notifications**. "Set up ntfy for me" makes a secret name for the free
[ntfy](https://ntfy.sh) app; Discord, Telegram, Pushover, Pushbullet, Prowl, Slack and Google Chat
work too. Each person chooses what to hear about, all recipes or only their own, one message per
check or per recipe, quiet hours and a daily summary.

- People only hear about things they may do in Companion. Someone who can't approve tags gets no
  messages about tags. Taking a permission away counts at once.
- When something is wrong, whoever can fix it gets the details. Everyone else gets one plain
  sentence, with the advice to tell the admin.
- These messages have nothing to do with `NOTIFY_URL`: that stays the address for the whole
  household, and only admins can change it.
- Companion's server sends the messages, so people who are not admins can't use just any address.
  Add your own servers with `NOTIFY_SERVERS`, for example `ntfy.example.com, 192.168.1.20:8080`
  (without a port: only the normal ones, 80 and 443), or a whole type of
  [Apprise](https://github.com/caronc/apprise) service such as `matrix://`.
- `NOTIFY_PEOPLE=false` switches this off for everyone. On the People page, an admin sees who gets
  messages and can remove an address, but never sees the address itself.
- Addresses are kept in `my-notifications.json` in the data folder, readable only by Companion.
- Someone who is removed from Mealie can't sign in any more, but also take them off the list under
  People: that stops their messages.

Check that messages to `NOTIFY_URL` arrive (sends one test message, changes nothing):
```bash
docker exec mealie-companion companion test-notify
```

## How this is built
AI tools help write the code; I decide what gets built, test it and fix what breaks.
So far it has passed its automated tests against a simulated Mealie; testing on a real
Mealie server is in progress.

`.github/workflows/mealie-release.yml` is made to test each new release of Mealie: GitHub starts that release, new and empty,
and `tests/real_mealie.py` has Companion parse, change, undo, copy, back up, merge and delete in it. The result becomes an issue, and a
person decides whether the version is added to the tested ones. You can run the same test on your computer, only on a Mealie that you
throw away afterwards:
```bash
docker run -d --name mealie-test -p 127.0.0.1:9925:9000 ghcr.io/mealie-recipes/mealie:v3.33.0
python -m tests.real_mealie http://127.0.0.1:9925 --throwaway --wait 240
docker rm -f -v mealie-test
```
It refuses an address that is not your own computer, and a Mealie that is in use: with recipes, foods, tags, categories, cookbooks, backups or a second user.

## License
[AGPL-3.0](LICENSE)
