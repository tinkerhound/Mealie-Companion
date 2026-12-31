# Companion's API

For your own script, dashboard, Home Assistant, or a small program on the computer that runs the AI.

- [Start in 2 minutes](#start-in-2-minutes)
- [Keys and safety](#keys-and-safety)
- [Rules for every call](#rules-for-every-call)
- [Addresses](#addresses)
- [Errors](#errors)
- [Jobs](#jobs)
- [Control your AI](#control-your-ai): start, stop, pause or wake it, or [pause until something is done](#pause-until-something-is-done)
- [A helper for the AI computer](#a-helper-for-the-ai-computer)
- [Short examples](#short-examples)
- [What changed](#what-changed)

## Start in 2 minutes

1. In Companion, open **Settings, Access keys** (Mealie admins only) and make a key. It is shown **once**.
2. Put it in a file that only you can read, `companion-key.txt`, as one line:
   ```
   Authorization: Bearer mck_...
   ```
3. Ask how things are. Use your own server's address instead of `companion.local`.
   ```bash
   curl -H @companion-key.txt http://companion.local:9926/api/v1/status
   ```
4. You get one flat JSON object (shortened here):
   ```json
   {"state": "ok", "healthy": true, "problem": "", "waiting": 21, "mealie": "connected", "ai": "ready", "ai_waiting": 7, "last_check": "2026-12-28T22:55:00Z"}
   ```

The examples use `curl` 7.82 or newer (for `--json`). The answers come from a Companion with made-up recipes.

## Keys and safety

- **Send the key in a header:** `Authorization: Bearer mck_...`. Never in the address: that is refused (`key_in_address`), and you should then remove the key and make a new one.
- **One key for each thing** that uses the API. You can remove one without breaking the others, and History shows which key did what.
- **Companion keeps only a hash** of a key. A lost key can't be shown again: make a new one.
- At most 20 keys, each with its own name (at most 40 characters).

### What a key may do

Every key may **look** (all the `GET` addresses). Each thing it may **start** is a switch of its own, under Advanced options, off until you switch it on.

| Switch | Name in `may_start` | Opens | What it can change |
|---|---|---|---|
| Check for recipes now | `check` | `POST /api/v1/check` | The normal check. It does what Companion does by itself, with your settings, so it can change recipes |
| Ask for suggestions | `suggest` | `POST /api/v1/suggest` | Nothing in Mealie. The suggestion waits for your OK. Uses your AI |
| Run tests | `test` | `POST /api/v1/tests` | Nothing. A report only. Uses your AI (the parser test uses the parser) |
| Say that the AI is paused | `pause` | `POST /api/v1/ai` | What Companion says about the AI, and whether it asks the AI anything (during a pause it does not) |
| Also from outside your home | | | See below |

**No key can approve, reject, undo, restore or change a setting.** Those addresses do not exist. A key is not a sign-in for the web page, and a sign-in does not count here.

### From home, or from outside

- A key works **only from your home network**, unless "Also from outside your home" is on for it.
- "Home" means: every address of the request is a private one. A request to your public address (`PUBLIC_ADDRESS`), or one with a `Forwarded` header, counts as outside.
- From outside it works **only with https**, through your reverse proxy. The proxy must be in `TRUSTED_PROXY`, or be reached at your https `PUBLIC_ADDRESS`.
- Call Companion by its IP address, a name such as `companion.local` or `something.lan`, a name without a dot, or your `PUBLIC_ADDRESS`. Any other name is refused (`unknown_address`).

### Limits

| Limit | How much | When it starts again |
|---|---|---|
| Requests of one key | 120 in any 60 seconds | As the oldest ones turn 60 seconds old. `Retry-After` says when |
| Recipes for suggestions and tests, one key | 100 a day, together | At 00:00 **UTC**. `Retry-After` says how long that is |
| Checks asked for, all keys together | 1 every 30 seconds | `Retry-After` |
| Jobs, all keys together | 1 at a time, and 5 that [wait for the AI](#jobs) | When the running one ends |
| Wrong keys from one address | after 10, that address waits 15 minutes | `Retry-After`. Good keys keep working |

- A recipe counts when its job **starts**, also if the job fails or is stopped. A job that goes on after a pause does not count again.
- Refused requests count towards the 120 too, except those refused for the key itself or for coming from outside.

### Removing a key

Remove it, or switch something off, under Settings, Access keys. It counts at once; a running job stops before its next recipe.
If the file `access_keys.json` is damaged, no key works until it is repaired or removed.

## Rules for every call

- **Answers are JSON.** One exception: a request larger than 64 KiB gets a plain text `413` from the web server.
- **Sent bodies are one JSON object.** The `Content-Type` header is not checked.
- **Unknown fields in a body are refused** (`bad_request`). Unknown things after `?` in an address are ignored.
- **New fields may be added to answers later.** Ignore what you don't know.
- **`null` means not known**, or that it does not apply right now.
- **Times are UTC**, ISO 8601. Most look like `2026-01-31T18:00:00Z`; `since` under Waiting and `at` under History also have parts of a second. Use a real date parser.
- **Errors look like** `{"error": "a_code", "message": "words for a person"}`. Go by `error`; the words may change.
- Answers are never cached (`Cache-Control: no-store`), and no cookie is needed or set.
- **A web page on another site can't call the API** from the browser (there are no CORS headers). Call it from a server or a script.

## Addresses

All need a key. All can also answer with the [errors for every call](#errors).

| Address | Switch | Gives |
|---|---|---|
| [`GET /api/v1/`](#get-apiv1) | none | What this key may do |
| [`GET /api/v1/openapi.json`](#get-apiv1openapijson) | none | A machine-readable description |
| [`GET /api/v1/status`](#get-apiv1status) | none | How things are |
| [`GET /api/v1/settings`](#get-apiv1settings) | none | The settings, without secrets |
| [`GET /api/v1/waiting`](#get-apiv1waiting) | none | What needs your OK |
| [`GET /api/v1/history`](#get-apiv1history) | none | What was changed |
| [`GET /api/v1/jobs`](#get-apiv1jobs) | none | This key's jobs |
| [`GET /api/v1/jobs/<id>`](#get-apiv1jobsid) | none | One job with its results |
| [`POST /api/v1/jobs/<id>/stop`](#post-apiv1jobsidstop) | none (own jobs) | Stops a job |
| [`POST /api/v1/check`](#post-apiv1check) | `check` | Starts a check |
| [`POST /api/v1/ai`](#post-apiv1ai) | `pause` | Says how the AI is |
| [`POST /api/v1/suggest`](#post-apiv1suggest) | `suggest` | Asks for a suggestion |
| [`POST /api/v1/tests`](#post-apiv1tests) | `test` | Runs a test |

### `GET /api/v1/`

Switch: none. Fields sent: none. The last `/` may be left out.

| Field | Meaning |
|---|---|
| `name` | The name of this key |
| `version` | Companion's version |
| `may_start` | Which of `check`, `suggest`, `test`, `pause` are on |
| `recipes_left_today` | How many of today's 100 are left |
| `look` | The `GET` addresses |
| `start` | Each address that starts something, and `true` if this key may |
| `ai_pause_reasons` | Each [pause reason](#reasons) with its words |
| `ai_failed_reasons` | Each [failed reason](#reasons) with its words |

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/
```
```json
{"name": "Script", "version": "0.1.0", "may_start": ["check", "suggest", "test", "pause"], "recipes_left_today": 100,
 "look": ["/api/v1/status", "/api/v1/settings", "/api/v1/waiting", "/api/v1/history", "/api/v1/jobs", "/api/v1/openapi.json"],
 "start": {"/api/v1/check": true, "/api/v1/suggest": true, "/api/v1/tests": true, "/api/v1/ai": true},
 "ai_pause_reasons": {"in_use": "its computer is being used for something else", "...": "shortened"},
 "ai_failed_reasons": {"no_answer": "it was started but does not answer", "...": "shortened"}}
```
Errors: only those for every call.

### `GET /api/v1/openapi.json`

Switch: none. Fields sent: none. Gives an [OpenAPI](https://www.openapis.org) 3.1 description of these addresses, the same file as
[`companion/web/openapi.json`](../companion/web/openapi.json).

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/openapi.json
```
```json
{"openapi": "3.1.0", "info": {"title": "Mealie Companion", "version": "1", "description": "shortened"}, "...": "shortened"}
```
Errors: only those for every call.

### `GET /api/v1/status`

Switch: none. Fields sent: none. Flat, and always with the same names.

**Overall**

| Field | Meaning and values |
|---|---|
| `state` | `starting` (no status yet), `problem` (not healthy), `look` (healthy, but there is something to look at), `ok` |
| `healthy` | `true` or `false`; `null` while starting |
| `problem` | The worst problem in words, at most 250 characters; `""` if none |
| `problems` | How many problems |
| `dry_run` | `true`: dry run is on |
| `writing_stopped` | `true`: Companion has stopped writing to Mealie |
| `background_stopped` | `true`: someone pressed Stop on Home |
| `background_stopped_since` | When; `null` if not stopped |
| `changed_today` | Recipes changed by Companion today (by the server's time zone) |
| `last_check` | When the last check ran |
| `last_good_check` | When the last check without trouble ran |
| `job_running` | `true`: a job of an access key is running. One that only waits for the AI does not count |

**Waiting for your OK** (numbers; `null` if the list can't be read)

| Field | Kind of thing |
|---|---|
| `waiting` | All of them |
| `waiting_steps` | Clearer steps |
| `waiting_names` | Step names |
| `waiting_easy` | Easy versions |
| `waiting_easy_sync` | Recipes and their easy copies that differ |
| `waiting_titles` | New titles |
| `waiting_tags` | Tags for a recipe |
| `waiting_new_names` | New tags or categories |
| `waiting_deletes` | Tags to delete |

**Mealie and the AI**

| Field | Meaning and values |
|---|---|
| `mealie` | `connected`, `not_reachable`, `refused` (the sign-in is not accepted), `unknown` |
| `mealie_version` | Mealie's version |
| `ai` | See the next table |
| `ai_paused_reason` | A [pause reason](#reasons), when a program paused the AI and gave one |
| `ai_paused_text` | The reason and note in words |
| `ai_paused_until` | When the pause ends by itself |
| `ai_failed_reason` | A [failed reason](#reasons), when a program said the AI can't be started |
| `ai_failed_text` | The reason and note in words |
| `ai_busy` | `true`: Companion has a question to the AI running right now |
| `ai_can` | What this version can do for a program that pauses the AI, the same list as `can` [there](#post-apiv1ai) |
| `ai_last_seen` | When the AI last answered Companion, since Companion started |
| `ai_waiting` | Recipes that Companion will ask the AI about by itself; `0` with AI off, `null` while starting |

| `ai` | Meaning |
|---|---|
| `off` | No AI is set up |
| `ready` | Nothing says it is away: the last try or look did not fail |
| `not_answering` | It did not |
| `paused` | A program paused it, or the dry run keeps Companion from asking (`AI_DURING_DRY_RUN=false`) |
| `failed` | A program says it can't be started |
| `not_used` | Set up, but not in use yet, for example right after a start |

**What it is busy with** (`null` when it is not on a recipe)

| Field | Meaning |
|---|---|
| `working_on` | What it does, in words |
| `working_recipe` | The recipe's name |
| `working_done` | How many are done before this one; `null` if the total is not known |
| `working_total` | How many in all |

**Version**

| Field | Meaning |
|---|---|
| `version` | Companion's version |
| `build` | Short build id; `null` if the image has no note about it |
| `build_date` | When it was built |
| `update_available` | `true` a newer one was found, `false` none, `null` not known or update checks are off |

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/status
```
```json
{"state": "ok", "healthy": true, "problem": "", "problems": 0,
 "waiting": 21, "waiting_steps": 5, "waiting_names": 4, "waiting_easy": 0, "waiting_easy_sync": 0, "waiting_titles": 2,
 "waiting_tags": 9, "waiting_new_names": 1, "waiting_deletes": 0, "changed_today": 0,
 "last_check": "2026-12-28T22:55:00Z", "last_good_check": "2026-12-28T22:55:00Z",
 "mealie": "connected", "mealie_version": "v3.33.0",
 "ai": "ready", "ai_paused_reason": null, "ai_paused_text": null, "ai_paused_until": null,
 "ai_failed_reason": null, "ai_failed_text": null, "ai_busy": false, "ai_can": ["failed", "alive", "again_within", "busy", "wait"],
 "ai_last_seen": "2026-12-28T22:55:09Z", "ai_waiting": 7,
 "dry_run": true, "writing_stopped": false, "background_stopped": false, "background_stopped_since": null,
 "working_on": null, "working_recipe": null, "working_done": null, "working_total": null, "job_running": false,
 "version": "0.1.0", "build": "aaaaaaa", "build_date": "2026-12-21T18:00:00Z", "update_available": true}
```
Errors: only those for every call.

### `GET /api/v1/settings`

Switch: none. Fields sent: none.

| Field | Meaning |
|---|---|
| `settings` | Every setting as text, by its name in `settings.yml` (see [Settings](../README.md#settings)). A name and password inside an address show as `***` |
| `secrets_set` | The names of the secrets that are set. Their values are never given |

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/settings
```
```json
{"secrets_set": ["MEALIE_TOKEN"], "settings": {"AI_MODEL": "pretend", "DRY_RUN": "true", "...": "shortened"}}
```
Errors: only those for every call.

### `GET /api/v1/waiting`

Switch: none. Looking only: nothing here can approve.

| Sent (after `?`) | Type | Range | Default | Required |
|---|---|---|---|---|
| `limit` | whole number | 1 or more; above 100 counts as 100 | 20 | no |
| `kind` | text | one of the kinds below; only these | all | no |

| Field | Meaning |
|---|---|
| `total` | How many wait in all; with `kind`: of that kind |
| `items` | The oldest first. Each has the fields below |
| `id` | An id for this suggestion |
| `kind` | `steps`, `names`, `easy`, `easy-sync`, `titles`, `tags`, `new-tag`, `delete-tag`, `food-word` |
| `title` | A heading in words |
| `detail` | A line in words |
| `since` | Since when it waits |
| `recipe` | The last part of the recipe's address in Mealie; `null` for `new-tag`, `delete-tag` and `food-word` |
| `recipes` | Names of the recipes it is about |
| `suggestion` | The whole suggestion. **Its fields depend on the kind** and may change between versions |

```bash
curl -H @companion-key.txt "http://companion.local:9926/api/v1/waiting?limit=1"
```
```json
{"total": 21, "items": [{"id": "tags:df6903f9-c665-4a74-bfe9-7436637ffd60", "kind": "tags", "title": "Tags for Pot Roast",
  "detail": "Main, Easy", "since": "2026-12-28T22:54:26.967375+00:00", "recipe": "pot-roast", "recipes": ["Pot Roast"],
  "suggestion": {"name": "Pot Roast", "model": "fake-model", "choices": [{"name": "Main", "value": "Main", "category": true}], "...": "shortened"}}]}
```
Errors: `bad_request` (400) for a wrong `limit` or `kind`.

### `GET /api/v1/history`

Switch: none. Changes to recipes and tags, the newest first. Never which person did it.

| Sent (after `?`) | Type | Range | Default | Required |
|---|---|---|---|---|
| `limit` | whole number | 1 or more; above 100 counts as 100 | 20 | no |
| `since` | time | such as `2026-01-31T18:00:00Z`; only what was changed after it | all | no |

| Field | Meaning |
|---|---|
| `items` | Each has the fields below |
| `at` | When |
| `type` | `recipe` or `tag` |
| `name` | The recipe's or tag's name |
| `recipe` | The last part of the recipe's address; `null` for a tag |
| `what` | What happened, in words |
| `state` | For a recipe: `pending`, `written`, `failed` or `undone`; `null` for a tag |
| `added` | Tags added to the recipe (a list of names) |
| `removed` | Tags taken off |
| `by` | `service`, `command`, `web`, `key`, or `null` if not noted |

```bash
curl -H @companion-key.txt "http://companion.local:9926/api/v1/history?limit=1"
```
```json
{"items": [{"at": "2026-12-28T22:56:53.882841Z", "type": "recipe", "name": "Potato Bread", "recipe": "potato-bread",
  "what": "Other measurements added", "state": "written", "added": [], "removed": [], "by": "service"}]}
```
To get only what is new, send the `at` of the newest one you have as `since`. If more than `limit` changed, you get the newest ones.

Errors: `bad_request` (400) for a wrong `limit` or `since`.

### `GET /api/v1/jobs`

Switch: none. Fields sent: none. `items` is a list of **this key's** jobs, the newest first, without `results`. The fields are under [Jobs](#jobs).

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/jobs
```
```json
{"items": [{"id": "85d904ce1850478e", "kind": "test", "test": "parse", "parser": "nlp", "state": "done", "done": 1, "total": 1,
  "started": "2026-12-28T22:55:25Z", "finished": "2026-12-28T22:55:25Z", "problem": "", "waiting_for_ai": false}]}
```
Errors: only those for every call.

### `GET /api/v1/jobs/<id>`

Switch: none. Fields sent: none. One of this key's jobs, with `results`.

```bash
curl -H @companion-key.txt http://companion.local:9926/api/v1/jobs/36772ea3b623c5f1
```
```json
{"id": "36772ea3b623c5f1", "kind": "suggest", "what": "steps", "recipe": "tomato-soup", "state": "done", "done": 1, "total": 1,
 "started": "2026-12-28T22:55:12Z", "finished": "2026-12-28T22:55:13Z", "problem": "", "waiting_for_ai": false,
 "results": [{"recipe": "tomato-soup", "name": "Tomato Soup", "result": "There is a new suggestion for Tomato Soup.", "report": ""}]}
```
Errors: `not_found` (404): this key has no such job.

### `POST /api/v1/jobs/<id>/stop`

Switch: none; a key may always stop its own job. Fields sent: none. Answers `202` with the job (without `results`) at once; it may still say `running`.
The job stops after the recipe it is busy with. If that was the last one, it ends as `done`.

```bash
curl -X POST -H @companion-key.txt http://companion.local:9926/api/v1/jobs/e3927d77af47e2bd/stop
```
```json
{"id": "e3927d77af47e2bd", "kind": "test", "test": "cleanup", "level": "light", "state": "running", "done": 0, "total": 3,
 "started": "2026-12-28T22:55:29Z", "finished": null, "problem": "", "waiting_for_ai": false}
```
Errors: `not_found` (404).

### `POST /api/v1/check`

Switch: `check`. Fields sent: none. Starts the normal check now instead of after `POLL_SECONDS`. Answers `202`.

| Field | Meaning |
|---|---|
| `asked` | `true` |
| `last_check` | When the check before this one ran. The new one is done when `last_check` in the status changes |
| `message` | Words for a person |

```bash
curl -X POST -H @companion-key.txt http://companion.local:9926/api/v1/check
```
```json
{"asked": true, "last_check": "2026-12-28T22:55:00Z", "message": "The check starts in a moment. It is done when last_check in /api/v1/status changes."}
```
Errors: `switched_off` (403); `just_checked` (429, `Retry-After`).

### `POST /api/v1/ai`

Switch: `pause`. For a program of your own that knows how the AI is. See [the helper](#a-helper-for-the-ai-computer).

| Sent | Type | Range | Default | Required |
|---|---|---|---|---|
| `state` | text | `paused`, `failed`, `back`, `alive` | | **yes** |
| `reason` | text | one of the [reasons](#reasons): the pause list for `paused`, the failed list for `failed` | none | no |
| `note` | text | your own words; longer than 80 characters is cut; never a key | none | no |
| `minutes` | whole number | 1 to 1440; how long a pause lasts | 15 | no |
| `again_within` | whole number | 1 to 1440 minutes, or `null` | none | no |

| `state` | Means | Effect |
|---|---|---|
| `paused` | Don't use the AI for now | Companion asks it nothing, whoever wants something. What it was doing [waits and goes on afterwards](#pause-until-something-is-done). New jobs of keys are refused, unless they say `wait`. Ends at `until`, or with `back` |
| `failed` | It can't be started | Only told on Home; holds nothing up. Ends with `back`, or when Companion sees the AI answer |
| `back` | It can be used again | Ends both. Companion tries the AI at its next check |
| `alive` | Only: my program still runs | Nothing about the AI changes |

- **`again_within`** is a promise: "you will hear from me within so many minutes". If it passes, Home says since when nothing was heard.
  **Send it every time**: a call without it takes the promise back.
- `reason`, `note` and `minutes` are checked but not used with `back` and `alive`.
- `reason` and `note` are only shown (everyone who can open Companion sees them). Nothing depends on them.
- One state for everyone: the last program to speak counts. Only `again_within` is kept for each key.

| Field | Meaning |
|---|---|
| `state` | What you sent |
| `reason` | The reason noted, or `null` |
| `text` | Reason and note in words, or `null` |
| `until` | With `paused`: when the pause ends by itself; else `null` |
| `expected` | When you must speak again at the latest; `null` without `again_within` |
| `ai_waiting` | Recipes that wait for the AI; `0` with AI off, `null` while starting. Enough to decide whether to start the AI |
| `busy` | `true`: Companion has a question to the AI running right now. After `paused`: once it is `false`, no question comes until the pause is over. Send `paused` again to look; that is harmless |
| `can` | What this version can do: `failed`, `alive`, `again_within`, `busy`, `wait`. No `can` in the answer: an older version, that refuses fields it does not know |
| `message` | Words for a person |

```bash
curl -H @companion-key.txt --json '{"state": "paused", "reason": "in_use", "note": "Video call", "again_within": 10}' http://companion.local:9926/api/v1/ai
```
```json
{"state": "paused", "reason": "in_use", "text": "its computer is being used for something else (“Video call”)",
 "until": "2026-12-28T23:10:12Z", "expected": "2026-12-28T23:05:12Z", "ai_waiting": 7, "busy": false,
 "can": ["failed", "alive", "again_within", "busy", "wait"], "message": "The pause ends by itself at that time. Say paused again before then to go on."}
```
```bash
curl -H @companion-key.txt --json '{"state": "failed", "reason": "updating", "again_within": 10}' http://companion.local:9926/api/v1/ai
curl -H @companion-key.txt --json '{"state": "alive", "again_within": 10}' http://companion.local:9926/api/v1/ai
curl -H @companion-key.txt --json '{"state": "back"}' http://companion.local:9926/api/v1/ai
```
```json
{"state": "failed", "reason": "updating", "text": "it is stuck in an update", "until": null, "expected": "2026-12-28T23:05:12Z", "ai_waiting": 7, "busy": false, "can": ["failed", "alive", "again_within", "busy", "wait"], "message": "This ends when a program says back, or when Companion sees the AI answer."}
{"state": "alive", "reason": null, "text": null, "until": null, "expected": "2026-12-28T23:05:12Z", "ai_waiting": 7, "busy": false, "can": ["failed", "alive", "again_within", "busy", "wait"], "message": "Noted. This changes nothing about the AI."}
{"state": "back", "reason": null, "text": null, "until": null, "expected": null, "ai_waiting": 7, "busy": false, "can": ["failed", "alive", "again_within", "busy", "wait"], "message": "Companion tries the AI at its next check, which starts in a moment."}
```
Errors: `bad_request` (400), `switched_off` (403), `not_now` (503).

#### Reasons

| `reason` with `paused` | Words |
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

| `reason` with `failed` | Words |
|---|---|
| `no_answer` | it was started but does not answer |
| `crashed` | it stops again right after it starts |
| `updating` | it is stuck in an update |
| `low_memory` | there is not enough free memory for it |
| `not_installed` | it is not installed, or can't be found |
| `no_connection` | there is no connection to its computer |

### `POST /api/v1/suggest`

Switch: `suggest`. The AI makes one suggestion for one recipe; it waits for your OK. Answers `202` with a [job](#jobs). Counts 1 recipe.

| Sent | Type | Range | Required |
|---|---|---|---|
| `recipe` | text | the last part of the recipe's address in Mealie, such as `tomato-soup`, or its whole address | **yes** |
| `what` | text | `steps`, `names`, `easy`, `tags` | **yes** |
| `wait` | `true` or `false` | `true`: during a pause of the AI, start the job and let it wait. Without it you get `ai_paused` then | no |

```bash
curl -H @companion-key.txt --json '{"recipe": "tomato-soup", "what": "steps"}' http://companion.local:9926/api/v1/suggest
```
```json
{"id": "36772ea3b623c5f1", "kind": "suggest", "what": "steps", "recipe": "tomato-soup", "state": "running", "done": 0, "total": 1,
 "started": "2026-12-28T22:55:12Z", "finished": null, "problem": "", "waiting_for_ai": false, "results": []}
```
Errors: `bad_request` (400), `switched_off` (403), `ai_off`, `ai_paused`, `ai_away`, `busy` (409), `enough_for_today` (429), `not_now` (503).
A recipe that is not there is only found out by the job: it ends as `failed`.

### `POST /api/v1/tests`

Switch: `test`. Tries the clean-up, the tags or the parser on recipes. Saves nothing, changes nothing. Answers `202` with a [job](#jobs).

| Sent | Type | Range | Default | Required |
|---|---|---|---|---|
| `kind` | text | `cleanup`, `tags`, `parse` | | **yes** |
| `recipes` | list of text | 1 to 10, written as for `suggest`; doubles count once | | **yes** |
| `level` | text | `light`, `normal`, `thorough`; only with `cleanup` | your setting | no |
| `parser` | text | `nlp`, `brute`, `openai`; only with `parse` | your setting | no |
| `wait` | `true` or `false` | as for `suggest`; no effect with `parse` | `false` | no |

`parse` needs no AI of Companion's.

```bash
curl -H @companion-key.txt --json '{"kind": "parse", "recipes": ["tomato-soup"]}' http://companion.local:9926/api/v1/tests
```
```json
{"id": "85d904ce1850478e", "kind": "test", "test": "parse", "parser": "nlp", "state": "running", "done": 0, "total": 1,
 "started": "2026-12-28T22:55:25Z", "finished": null, "problem": "", "waiting_for_ai": false, "results": []}
```
Errors: `bad_request` (400), `switched_off` (403), `ai_off`, `ai_paused`, `ai_away` (not for `parse`), `busy` (409), `enough_for_today` (429), `not_now` (503).

## Errors

Where a wait is given, it is in the **`Retry-After` header**, in seconds. There is no wait field in the JSON.

| Code | HTTP | What it means | What to do | `Retry-After` |
|---|---|---|---|---|
| `bad_request` | 400 | Something in the request is wrong | Read `message`, fix it | none |
| `key_in_address` | 400 | A key was put in the address | Remove that key, make a new one | none |
| `no_key` | 401 | No `Authorization: Bearer` header | Send it | none |
| `wrong_key` | 401 | The key does not work, or was removed | Don't keep trying; make a new one | none |
| `only_at_home` | 403 | This key only works at home | Call from home, or switch on outside | none |
| `needs_https` | 403 | From outside only with https | Use https | none |
| `switched_off` | 403 | This switch is off for the key | An admin switches it on | none |
| `not_found` | 404 or 405 | No such address or job, or the wrong method | Check the address | none |
| `ai_off` | 409 | The AI is off in Companion | Set it up first | none |
| `ai_paused` | 409 | A program paused the AI | Try again later, or send `"wait": true` | 60 |
| `ai_away` | 409 | Nobody was there at the last look (every 5 minutes) | Try again later | 60 |
| `busy` | 409 | Another job runs, Companion's pages started something, or 5 jobs wait for the AI already | Try again later | 60 |
| `too_much` | 413 | The request is too large. Above 64 KiB you get plain text instead | Send less | none |
| `unknown_address` | 421 | Companion does not know the name you called it by | Use the IP address, or set `PUBLIC_ADDRESS` | none |
| `too_many_wrong_keys` | 429 | Too many wrong keys from your address | Fix the key, then wait | up to 900 |
| `too_many_requests` | 429 | Over 120 requests in a minute | Slow down | up to 60 |
| `enough_for_today` | 429 | 100 recipes used today | Wait for 00:00 UTC | the seconds until then |
| `just_checked` | 429 | A check was asked for less than 30 seconds ago | Wait | up to 30 |
| `not_set_up` | 503 | Companion is not set up yet | Finish the setup | none |
| `keys_damaged` | 503 | The list of keys can't be read | Repair or remove `access_keys.json` | none |
| `not_now` | 503 | Companion can't write its data folder | Look at the container's log | 60 |
| `went_wrong` | 500 | Something failed inside Companion | Look at the container's log | none |

**For every call:** `key_in_address`, `no_key`, `wrong_key`, `only_at_home`, `needs_https`, `too_many_wrong_keys`, `too_many_requests`,
`unknown_address`, `not_set_up`, `keys_damaged`, `went_wrong`.

## Jobs

Suggestions and tests take a while, so they run as jobs.

1. **Start:** `POST /api/v1/suggest` or `/api/v1/tests`. You get `202` and an `id`.
2. **Ask how it goes:** `GET /api/v1/jobs/<id>` every few seconds until `state` is not `running`.
3. **Stop:** `POST /api/v1/jobs/<id>/stop`.

| Field | Meaning and values |
|---|---|
| `id` | The job |
| `kind` | `suggest` or `test` |
| `what`, `recipe` | Suggestion only: what was asked, for which recipe |
| `test` | Test only: `cleanup`, `tags`, `parse` |
| `level` | Test `cleanup` only |
| `parser` | Test `parse` only |
| `state` | `running`, `done`, `failed`, `stopped` |
| `done`, `total` | Recipes finished, and in all |
| `started`, `finished` | Times; `finished` is `null` while running |
| `problem` | Why it failed or stopped, in words; `""` if it did not |
| `waiting_for_ai` | `true`: a program paused the AI, and the job goes on by itself after that. `state` stays `running` meanwhile |
| `results` | One per recipe done: `recipe`, `name`, `result` (short words for a person) and `report` (the long text of a test; `""` for a suggestion). Not in the list of jobs or the answer to stop |

- **One job at a time**, for all keys together. Jobs that wait for the AI don't count; at most 5 can wait.
- **During a pause** a job that runs already waits, also without `wait`. After the pause it goes on with the recipe that was cut off; `results` keeps what was done.
  It reads that recipe again. The settings of that moment count, but what you sent, such as `level`, stays.
- **It waits at most 12 hours**, all pauses together. Then it ends as `failed`, and `problem` says so. Stop it any time.
- **The last 20 jobs** (of all keys) are kept, in memory. **A restart forgets them all**, also a running one.
- A key only sees its own jobs.
- Removing the key, or switching off its task, stops the job before the next recipe.

## Control your AI

Every way to have the AI there when it is needed, and off when it is not. It does not matter which AI it is, on your own computer or in the cloud.
You can use more than one of these together.

| What you want | Way | What it needs |
|---|---|---|
| Start the AI (or wake its computer) only when there is work, and stop it after | [Companion calls your helper](#companion-calls-your-helper) | Something that is always on and can receive a web request |
| The AI starts when it is needed, and nothing can receive a request | [Your helper asks Companion](#your-helper-asks-companion) | A script on the AI computer, a key with "Say that the AI is paused" |
| No AI while other programs run | [Pause it](#pause-it) with `in_use` | The same |
| No AI at fixed hours, or to save power | [Pause it](#pause-it) with `schedule` or `save_energy` | A scheduled task, such a key |
| Pause by hand, now and then | [Pause it](#pause-it) with `by_hand` | A shell, such a key |
| Free the memory when the AI is idle | [Stop, unload or sleep](#stop-unload-or-sleep) | Often only a setting of the AI program |
| Start the AI at the first question, without a helper | [A gateway in between](#a-gateway-in-between) | A proxy that can do that |
| Stay inside the limits of a cloud AI | [Cloud AI](#cloud-ai) | Nothing to start |

| Way | What happens when something fails |
|---|---|
| Companion calls your helper | Helper down: Companion goes on without it, tells it again every 5 minutes, and says so under Settings, AI. AI does not come up: recipes wait, as without a helper |
| Your helper asks Companion | Helper down: Home says since when nothing was heard (`again_within`). Companion down: the helper leaves the AI off |
| Pause | Script crashed: the pause ends by itself after `minutes` |
| A gateway | AI does not start in time: the question fails, and the recipe is tried again later |
| Nothing at all | Recipes wait until the AI answers. Companion looks every 5 minutes. You can get a message (`AI_ALERT_MINUTES`) |

**Marked "not tried":** what this chapter says about other programs was not tried together with Companion. Check their own documentation.

### Companion calls your helper

Set it up under **Settings, AI, Advanced options** (Mealie admins only). Both the address and the key are kept as secrets.

| Setting | Meaning |
|---|---|
| `AI_HELPER_URL` | The `http://` or `https://` address to call. A part after `?` is fine. Empty = off |
| `AI_HELPER_KEY` | Optional. Sent as `Authorization: Bearer <key>` |
| `AI_HELPER_DONE_MINUTES` | How long nothing must have happened before `done`; 10 |

**Send a test to the helper** (the button there) sends `"event": "test"`. Companion sends one `POST` with this JSON:

```json
{"event": "needed", "ai_waiting": 3, "ai": "not_answering", "at": "2026-12-28T22:55:00Z", "version": "0.1.0"}
```

| Field | Meaning |
|---|---|
| `event` | `needed`, `done` or `test` |
| `ai_waiting` | How many recipes wait for the AI. With `needed` it can be `0`: then someone pressed a button on a page, or a key asked for a job |
| `ai` | `ready`, `not_answering` (or not known yet), `paused`, `failed` |
| `at` | When it was sent, UTC |
| `version` | Companion's version |

No names of recipes, no addresses, nothing about people.

| `event` | When | How often |
|---|---|---|
| `needed` | Something needs the AI, and it is away or not known to be there (also the first time after `done`) | At once, then every 5 minutes while that goes on (or after your `wait_seconds`, if that is longer) |
| `done` | Nothing waits, and nothing was asked for `AI_HELPER_DONE_MINUTES` | Once, until the AI is needed or used again. Also once after Companion starts. When it does not arrive: again every 5 minutes |

- **During a pause** (a program said `paused`) there is no `needed`. `done` can still come.
- **After Stop on Home** the recipes that wait do not count. A button on a page still does.
- `done` means that **Companion** is done. If something else uses the AI too, your helper has to look at that itself.
- The same event can come twice. Starting what already runs must do no harm.
- Questions from commands that you run by hand in the container are not seen by this.

**Your answer:** any `2xx` within 10 seconds means "heard". So answer first, then start the AI. Redirects are not followed.
You may send JSON of at most 64 KiB, with:

| Field | Type | Range | Default |
|---|---|---|---|
| `wait_seconds` | number | 0 to 600; more counts as 600 | 120 |

So long, Companion looks every 10 seconds whether the AI is there, and goes on as soon as it is. It can only see that if the AI server has a list of
models. If yours has none, or to be quicker, send [`{"state": "back"}`](#post-apiv1ai) when the AI is up; and `failed` when it does not come up.

**A job with a key** (`suggest`, `tests`) does not wait for the helper: you get `ai_away`, and your helper is called. Try again after `Retry-After`.

#### A receiver in Python

Standard library only. Runs on the AI computer, or on any device that is always on. Tried with a made-up AI only.

1. Change the two commands to what starts and stops your AI, and try both by hand first. The helper answers before they run, so Companion does not see it when one fails: look at the helper's own output.
2. Choose a long random key. Start it with that key: `AI_HELPER_KEY=... python3 helper.py`.
3. In Companion: `AI_HELPER_URL` = `http://<that device>:8099/`, `AI_HELPER_KEY` = the same key. Press **Send a test to the helper**.

```python
import hmac, json, os, subprocess, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = os.environ["AI_HELPER_KEY"]  # the same as in Companion
START = ["systemctl", "start", "ollama"]  # needs the right to do so; or a script that wakes a computer or starts a cloud server
STOP = ["systemctl", "stop", "ollama"]
one_at_a_time = threading.Lock()

def run(command):
    with one_at_a_time:
        subprocess.run(command, timeout=300)

class Helper(BaseHTTPRequestHandler):
    def do_POST(self):
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {KEY}".encode()):
            return self.answer(401, {})
        try:
            size = int(self.headers.get("Content-Length", 0))
            event = json.loads(self.rfile.read(min(size, 10_000)))["event"]
        except (ValueError, KeyError, TypeError):
            return self.answer(400, {})
        command = {"needed": START, "done": STOP}.get(event)
        if command:  # in the background: the answer must not wait for it
            threading.Thread(target=run, args=(command,), daemon=True).start()
        self.answer(200, {"wait_seconds": 90} if event == "needed" else {})

    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8099))), Helper).serve_forever()
```

Only for your home network: without https, the key can be read on the way.

#### Home Assistant, Node-RED, n8n, a cloud function

Anything that can receive a webhook works. For **Home Assistant** (not tried), with `AI_HELPER_URL` = `http://homeassistant.local:8123/api/webhook/<a long random id>`:

```yaml
automation:
  - alias: Companion needs the AI
    triggers:
      - trigger: webhook
        webhook_id: "<a long random id>"
        allowed_methods: [POST]
        local_only: true
    conditions: "{{ trigger.json.event == 'needed' }}"
    actions:
      - action: wake_on_lan.send_magic_packet  # needs the Wake on LAN integration
        data:
          mac: "aa:bb:cc:dd:ee:ff"
```

- The random id is the password there; leave `AI_HELPER_KEY` empty.
- Home Assistant also answers "fine" for an id it does not know. So after a test, look whether the automation really ran.
- A second automation with `'done'` can put the computer to sleep.
- **A cloud function** needs an `https://` address and should check the key. Make sure that `done` really ends what costs money, and set a limit at the
  provider too: if Companion or your internet is down, no `done` comes.

### Your helper asks Companion

The other way round: every few minutes your program sends `alive` and reads `ai_waiting` from the answer. Companion needs no way to reach that computer.
It takes up to one round before the AI starts, and the program must run on a computer that is awake. The examples do not stop an AI that has nothing to do:
to add that, stop it when `ai_waiting` was `0` for a few rounds (someone who then presses a button in Companion waits until the next round), or use `done` above.
Complete examples: [A helper for the AI computer](#a-helper-for-the-ai-computer).

### Pause it

Send `paused` with a [reason](#reasons) to [`POST /api/v1/ai`](#post-apiv1ai). Companion then asks the AI nothing, and Home calmly says why, and what waits.
A pause does not stop the AI itself: do that in the same script.

**While other programs run:** the [helper below](#a-helper-for-the-ai-computer) does this, with a list of programs.

**At fixed hours**, for example with cron. One pause lasts at most 1440 minutes (24 hours), and ends by itself:

```bash
# every day at 17:00: no AI for 6 hours
0 17 * * * curl -s -H @/home/me/companion-key.txt --json '{"state": "paused", "reason": "schedule", "minutes": 360}' http://companion.local:9926/api/v1/ai
```

On Windows, Task Scheduler can run the same `curl` line from a script. Use `save_energy` as the reason when that is why.

**By hand:**

```bash
curl -H @companion-key.txt --json '{"state": "paused", "reason": "by_hand", "minutes": 120}' http://companion.local:9926/api/v1/ai
curl -H @companion-key.txt --json '{"state": "back"}' http://companion.local:9926/api/v1/ai
```

### Pause until something is done

For "I need the memory for something else now, go on afterwards". Works for any program that can send a web request.

1. **Say `paused`**, with a `reason`, `minutes` and `again_within`.
2. **Is `busy` `true` in the answer?** Then Companion is still getting one answer. Send `paused` again every few seconds until it is `false`,
   or until you don't want to wait any longer. An answer can take minutes.
3. **Free the memory:** stop the AI or unload its model. If a question was still running, it is cut off. That does no harm.
4. **Go on saying `paused`** within `minutes` and `again_within`, for as long as it takes.
5. **Start the AI, then say `back`** when it answers.

```bash
curl -H @companion-key.txt --json '{"state": "paused", "reason": "in_use", "minutes": 10, "again_within": 10}' http://companion.local:9926/api/v1/ai   # until "busy": false
# stop the AI, do the other thing; every 5 minutes the same line again; start the AI
curl -H @companion-key.txt --json '{"state": "back"}' http://companion.local:9926/api/v1/ai
```

| What was going on | What happens |
|---|---|
| Recipes that Companion does by itself | They wait. After `back` they are tried at once. It is not a failed try, and there is no alert |
| A button on a page, or a job of a key | It waits and says so. After the pause it goes on with the recipe or part that was cut off, and reads it again |
| Sorting all tags | Starts again from the beginning: it saves nothing before its end |
| The food in an ingredient line (`AI_FOODS`) | **Not done again:** the line is read without the AI |
| A command run by hand in the container | **Not done again:** it says that the AI is paused. `busy` does not see its questions |
| A job that waits when Companion restarts | **Gone**, as every job. Recipes that Companion does by itself are not |

- **You stopped the AI first?** When a question fails and `paused` comes within 5 seconds, it still counts as cut off by the pause.
- **The pause runs out** without `back`: Companion goes on as after `back`. If the AI is not there then, a job that waited ends as `failed`.
- A job also stops waiting after 12 hours, when someone stops it, and when its key or person may not do it any more.
- The button "Show the models on this server" under Settings, AI still works during a pause: it asks for a list, and loads no model.

### Stop, unload or sleep

From light to heavy. The first needs no helper at all.

| What | How | Good to know |
|---|---|---|
| Unload the model, keep the program | Ollama does this by itself, 5 minutes after the last question. Change it there with `OLLAMA_KEEP_ALIVE`, such as `1m`. At once: `ollama stop <model>` | The next question loads it again, which takes longer. Companion's look every 5 minutes loads no model |
| Stop the program | In your helper, at `done` or before `paused`: stop its service or process | Companion then says "not answering" while nothing needs it. That is harmless |
| Suspend the computer | In your helper, at `done`: for example `systemctl suspend` on Linux | Check first that nobody uses the computer. A computer that wakes for any network traffic is kept awake by the look every 5 minutes: let it wake only for a Wake-on-LAN signal |
| End a rented server | In your helper, at `done`: the provider's own command | Set a limit at the provider too |

**Waking a computer** goes with Wake-on-LAN, which has to be on in its BIOS/UEFI and network card. **Companion does not send that signal**, and from a
Docker container it usually would not get through to your network. Let something else that is always on do it at `needed`: Home Assistant, your router,
or the receiver above on a small device or on the server itself (outside Docker). Use a network cable: over Wi-Fi it often does not work.

### A gateway in between

Some programs sit between Companion and the AI, speak like OpenAI, and start the AI at the first question. [llama-swap](https://github.com/mostlygeek/llama-swap)
is one (not tried). Put the gateway's address in `AI_BASE_URL`, and the name it uses in `AI_MODEL`.

- **Raise `AI_TIMEOUT_SECONDS`** (Settings, AI, Advanced options, "Longest AI answer"; 180): starting the AI, loading the model and the whole answer must fit in it.
- The gateway itself must be on all the time. It mostly gives the list of models itself, so Companion then says `ready` while the AI is off. That is
  fine, and `AI_HELPER_URL` is then not needed: `needed` would only come after a question that failed.
- When to stop the AI again is a setting of the gateway.

### Cloud AI

- **Nothing to start or stop.** Leave `AI_HELPER_URL` empty.
- **Costs:** only questions cost money. The look every 5 minutes only asks for the list of models. Limit what Companion asks with `ONLY_TAG`, and by
  switching off what you don't use.
- **A limit is reached** (`429`, or no credit): the question fails, the recipes wait, and Companion tries again every 10 minutes. If a script of yours knows
  until when, let it say so: `{"state": "paused", "reason": "limit", "minutes": 600}`. Then nothing is asked until then.
- Set a spending limit at the provider too.

## A helper for the AI computer

A small program on the computer that runs the AI ([other ways](#control-your-ai)). Every few minutes it:

- says `paused` and stops the AI when a program on your list runs (a game, a video editor);
- starts the AI when recipes wait and it is down, and says `back`, or `failed`;
- else only says it is there.

Companion never starts or stops anything on another computer. It does not come with this program: the two below are examples.

### What to send, when

| What the helper sees | Send | With |
|---|---|---|
| A program on the list runs | `paused` | `reason: in_use`, `minutes: 10` (again each round) |
| AI answers, and you have not said `back` yet (first round, or after a pause or failure) | `back` | |
| AI answers, nothing new | `alive` | |
| AI is down | `alive` | read `ai_waiting` from the answer |
| AI is down and `ai_waiting` is more than 0 | start it, then `back` | |
| It did not come up | `failed` | a [failed reason](#reasons), such as `no_answer` |
| Every one of these | | `again_within: 10` |

```
every 3 minutes
 ├─ listed program running? ── yes ─> say paused, stop the AI
 └─ no
     ├─ AI answers? ── yes ─> say back (once), then alive
     └─ no ─> say alive, look at ai_waiting
               ├─ 0 or null, or Companion unreachable ─> leave it off
               └─ more ─> start the AI
                          ├─ answers within a minute ─> say back
                          └─ not ─> say failed
```

Good to know:

- **Companion unreachable:** still stop the AI for your programs, don't start it, try again next round.
- **AI off because there is no work:** Companion shows it as not answering. That is true, and harmless.
- Home says since when nothing was heard when the computer is off. To end that, send one call without `again_within`, or remove the key.
- Give the helper **its own key** with only "Say that the AI is paused" on. Put the key in `companion-key.txt` beside the script, or in `COMPANION_KEY`. Never in the code.
- The examples use Ollama. For another AI, change the address that is asked and the start and stop lines. Stopping ends every process with that name.

### PowerShell

Not tried on a Windows computer yet.

```powershell
$Url = if ($env:COMPANION_URL) { $env:COMPANION_URL } else { 'http://companion.local:9926' }
$Key = if ($env:COMPANION_KEY) { $env:COMPANION_KEY } else { ((Get-Content "$PSScriptRoot\companion-key.txt" -Raw).Trim() -split '\s+')[-1] }
$Busy = 'blender', 'obs64'   # process names without .exe: while one runs, the AI is stopped
$Ai = 'http://localhost:11434/api/version'

function Test-Ai { try { Invoke-RestMethod $Ai -TimeoutSec 5 | Out-Null; $true } catch { $false } }
function Start-Ai { Start-Process ollama -ArgumentList serve -WindowStyle Hidden }
function Stop-Ai { Get-Process 'ollama*', 'llama-server*' -ErrorAction SilentlyContinue | Stop-Process -Force }
function Send-State($State, $More = @{}) {   # nothing comes back when Companion can't be reached or says no
    $body = (@{ state = $State; again_within = 10 } + $More) | ConvertTo-Json -Compress
    try { Invoke-RestMethod "$Url/api/v1/ai" -Method Post -Body $body -ContentType 'application/json' -Headers @{ Authorization = "Bearer $Key" } -TimeoutSec 15 }
    catch { Write-Host "Companion: $($_.Exception.Message) $($_.ErrorDetails.Message)" }
}

$said = ''
while ($true) {
    if (Get-Process $Busy -ErrorAction SilentlyContinue) {
        if (Send-State 'paused' @{ reason = 'in_use'; minutes = 10 }) { $said = 'paused' }   # first: then a question that is cut off is asked again later
        Stop-Ai
    } elseif (Test-Ai) {
        $state = if ($said -eq 'back') { 'alive' } else { 'back' }
        if (Send-State $state) { $said = 'back' }
    } else {
        $answer = Send-State 'alive'
        if ($answer -and $answer.ai_waiting) {
            Start-Ai
            foreach ($i in 1..30) { Start-Sleep 2; if (Test-Ai) { break } }
            if (Test-Ai) { if (Send-State 'back') { $said = 'back' } }
            elseif (Send-State 'failed' @{ reason = 'no_answer' }) { $said = 'failed' }
        }
    }
    Start-Sleep 180
}
```

### Python

Standard library only.

```python
import json, os, subprocess, time, urllib.error, urllib.request

URL = os.environ.get("COMPANION_URL", "http://companion.local:9926") + "/api/v1/ai"
KEY = os.environ.get("COMPANION_KEY") or open(os.environ.get("COMPANION_KEY_FILE", "companion-key.txt")).read().split()[-1]
AI = "http://localhost:11434/api/version"  # answers when the AI is up (this is Ollama's)
BUSY = ["blender", "obs64"]  # while one of these runs, the AI is stopped

def busy():
    command = ["tasklist"] if os.name == "nt" else ["ps", "-A", "-o", "comm="]
    running = subprocess.run(command, capture_output=True, text=True).stdout.lower()
    return any(name.lower() in running for name in BUSY)

def ai_up():
    try:
        urllib.request.urlopen(AI, timeout=5).close()
        return True
    except OSError:
        return False

def start_ai():
    subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def stop_ai():
    subprocess.run(["taskkill", "/F", "/T", "/IM", "ollama*"] if os.name == "nt" else ["pkill", "ollama"], capture_output=True)

def tell(state, **more):  # the answer, or None when Companion can't be reached or says no
    body = json.dumps({"state": state, "again_within": 10, **more}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, body, {"Authorization": "Bearer " + KEY}), timeout=15) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        print("Companion says no:", error.code, error.read().decode(errors="replace"))
    except (OSError, ValueError) as error:
        print("Companion can't be reached:", error)

def once(said):  # one round; said: the last state Companion took from us
    if busy():
        heard = tell("paused", reason="in_use", minutes=10)  # first: then a question that is cut off is asked again later
        stop_ai()
        return "paused" if heard else said
    if ai_up():
        return "back" if tell("alive" if said == "back" else "back") else said
    answer = tell("alive")
    if not answer or not answer["ai_waiting"]:  # can't ask, or no work: leave it off
        return said
    start_ai()
    for _ in range(30):
        time.sleep(2)
        if ai_up():
            return "back" if tell("back") else said
    return "failed" if tell("failed", reason="no_answer") else said

if __name__ == "__main__":
    said = None
    while True:
        said = once(said)
        time.sleep(180)
```

## Short examples

### Home Assistant

Not tried in a real Home Assistant yet. In `secrets.yaml`: `mealie_companion: "Bearer mck_..."`.

```yaml
sensor:
  - platform: rest
    name: Mealie Companion
    resource: http://companion.local:9926/api/v1/status
    headers:
      Authorization: !secret mealie_companion
    value_template: "{{ value_json.state }}"
    json_attributes: [waiting, changed_today, last_check, mealie, ai, ai_waiting, problem]
    scan_interval: 300

rest_command:  # only with "Check for recipes now" on
  companion_check:
    url: http://companion.local:9926/api/v1/check
    method: post
    headers:
      Authorization: !secret mealie_companion
```

### A dashboard

Ask `GET /api/v1/status` once a minute, from the dashboard's server (not from the browser). One line of text for a small screen:

```bash
curl -s -H @companion-key.txt http://companion.local:9926/api/v1/status |
  python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["state"], "| waiting:", s["waiting"], "| AI:", s["ai"])'
```

### A test from the shell

```bash
curl -H @companion-key.txt --json '{"kind": "parse", "recipes": ["tomato-soup"]}' http://companion.local:9926/api/v1/tests
curl -H @companion-key.txt http://companion.local:9926/api/v1/jobs/<the id from the answer>
```

## What changed

New in this version (see also the [CHANGELOG](../CHANGELOG.md)):

- `POST /api/v1/ai`: the states `failed` and `alive`, the field `again_within`, and `expected` and `ai_waiting` in the answer.
- Status: the `ai` word `failed`, and `ai_failed_reason`, `ai_failed_text`, `ai_last_seen`, `ai_waiting`.
- `ai` in the status now goes by a look every 5 minutes, so it can say `not_answering` before any recipe needs the AI.
- Error `ai_away`.
- `AI_HELPER_URL`: Companion calls your own program when it needs the AI, and when it is done ([Control your AI](#control-your-ai)).
- `kind` for `GET /api/v1/waiting`, and `since` for `GET /api/v1/history`.
- `GET /api/v1/` also lists `ai_failed_reasons`.
- [Pause until something is done](#pause-until-something-is-done): during a pause nothing asks the AI, and jobs wait instead of failing.
  `busy` and `can` in the answer of `POST /api/v1/ai`, `ai_busy` and `ai_can` in the status, `wait` for suggestions and tests, `waiting_for_ai` in a job.
