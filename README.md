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
- Tags low-confidence results with **Needs review** (the tag must already exist in Mealie).
- Keeps a copy of each recipe before changing it, so changes can be undone.
- Health check, optional alerts (ntfy, webhooks or any Apprise URL), and a dry-run mode.

## Quick start
1. In Mealie, create a user for Companion with no extra permissions, turn on its advanced
   features (needed to see API Tokens), and create an API token.
2. Create a tag called `Needs review`.
3. Copy `env.example` to `.env`, fill in `MEALIE_URL` and `MEALIE_TOKEN`, then:
   ```bash
   docker compose up -d --build
   ```
4. Check it: `docker exec mealie-companion companion status`

**Unraid:** download the template, then pick it under Docker > Add Container:
```bash
curl -o /boot/config/plugins/dockerMan/templates-user/my-mealie-companion.xml https://raw.githubusercontent.com/tinkerhound/Mealie-Companion/dev/unraid/mealie-companion.xml
```
A Community Applications listing is planned.

## Ingredient ranges
Mealie stores one amount per ingredient, so a line like "4-5 cups water" cannot be saved as
a range. The `RANGES` setting decides what happens:

| `RANGES` | "4-5 cups water" becomes | "2-3 eggs" becomes |
|---|---|---|
| `text` (default) | left exactly as written, recipe tagged for review | left as written |
| `low` | 4 cups water | 2 eggs |
| `middle` | 4.5 cups water (rounded) | 3 eggs (rounded) |
| `middle-exact` | 4.5 cups water (not rounded) | 2.5 eggs |
| `high` | 5 cups water | 3 eggs |

With any setting except `text`, the note keeps what the recipe said (for example
"recipe says 4-5 cups"), and the recipe gets the **Needs review** tag so you can check it.

**Rounding (`middle`):** items without a unit (eggs, lemons) round to whole numbers; amounts
with a unit round to the nearest quarter (1/4 cup, 1/4 tsp), and to whole numbers from 10 up
(grams, ml). Halves round up. A rounded amount never falls outside the range.

**Limits:** when you scale a recipe in Mealie, the amount scales but the note does not.

## AI on or AI off
Companion works fully **without AI**: leave `AI_BASE_URL` and `AI_MODEL` empty.
Parsing, the review tag, undo, health and alerts don't need it.

AI-only extras (step clean-up now; tag suggestions and food matching planned) need an
OpenAI-compatible server, such as a local [Ollama](https://ollama.com). Set `AI_BASE_URL`
(for example `http://192.168.1.20:11434/v1`) and `AI_MODEL`.
`companion status` shows whether the AI can be reached.

**When the AI is asleep or unreachable**, parsing goes on and only the AI work waits. The
container stays healthy. `AI_UNAVAILABLE` says what a new recipe does:

| Value | What happens |
|---|---|
| `wait-then-continue` (default) | Waits for the AI up to `AI_WAIT_HOURS` (default 6), then goes on without it |
| `wait` | Waits until the AI is back |
| `continue` | Goes on without the AI at once |

With `AI_CATCH_UP=true` (default), a recipe that went on without the AI gets its AI pass
once the AI is back. Alerts (if `NOTIFY_URL` is set): one when a recipe has waited 30
minutes, and one when the AI is back. Nothing is sent for a short outage.

**`AI enhanced` tag:** a recipe gets this tag when an AI change is written to it (today:
an applied clean-up). Recipes the AI did not change get no tag. Rename it with `AI_TAG`,
or set `AI_TAG` empty for no tag. `undo` removes the tag again.

### Step clean-up (beta, AI on)
The AI **suggests** clearer, better-ordered steps; nothing changes until you apply it.
With `CLEANUP=true`, the service asks for a suggestion on each new recipe after parsing
it; `show` lists the ones waiting for you. Without it, use `suggest` by hand.
A suggestion is thrown away if it invents or changes an amount, time or temperature, drops
an ingredient, makes a food-safety claim, or can't keep step titles, ingredient links and
timers.
```bash
docker exec mealie-companion companion suggest <recipe-slug>   # ask; shows old and new steps
docker exec mealie-companion companion show                    # list waiting suggestions
docker exec mealie-companion companion apply <recipe-slug>     # write it (undo works)
docker exec mealie-companion companion reject <recipe-slug>    # drop it
docker exec mealie-companion companion eval cleanup /data/list.txt   # try many, change nothing
```
With `DRY_RUN=true`, `apply` only shows what it would do.
With `DRY_RUN=true` and `CLEANUP=true`, the service still saves suggestions, so you can
try the AI before writing anything (`AI_DURING_DRY_RUN=false` turns that off). Once
`DRY_RUN` is off and the recipe is parsed for real, such a suggestion is out of date:
`apply` refuses it; `reject` it and `suggest` again.
Read the "Check before approving" lines: for example, an amount the AI copied from the
ingredient list into a step. It is right today, but step text does not scale when you
change the servings in Mealie.

## Notifications
Set `NOTIFY_URL` to get messages: ntfy (`ntfys://ntfy.sh/your-topic`), a webhook
(`https://...`), or any [Apprise](https://github.com/caronc/apprise) URL.
Errors (wrong token, Mealie down for a while, self-test failing, writing stopped) always go
out, with a message when they are fixed. `NOTIFY_LEVEL` adds more:

| Level | Adds |
|---|---|
| `problems` | nothing more: errors only |
| `warnings` (default) | recipe skipped, untested Mealie version, recipes waiting for the AI, AI back |
| `review` | recipe tagged "Needs review", clean-up suggestion waiting for you |
| `activity` | every recipe parsed, new foods created |

Each event also has its own switch, `auto` (follows the level), `on` or `off`:
`NOTIFY_VERSION`, `NOTIFY_SKIPPED`, `NOTIFY_AI`, `NOTIFY_REVIEW`, `NOTIFY_SUGGESTION`,
`NOTIFY_PROCESSED`, `NOTIFY_FOODS`. For example, `NOTIFY_LEVEL=warnings` with
`NOTIFY_REVIEW=on` tells you only about recipes that need a look.

Review and activity messages come as one message per check (`NOTIFY_GROUPING=per-check`,
default) or one per recipe (`per-recipe`). `NOTIFY_SUMMARY=true` sends a daily summary at
`NOTIFY_SUMMARY_TIME` (default `08:00`, in the container's time zone `TZ`, which Unraid
sets; UTC if it is unset). On ntfy, errors are urgent, warnings and review normal, activity
and the summary low priority.

Check that messages arrive (sends one test message, changes nothing):
```bash
docker exec mealie-companion companion test-notify
```

## How this is built
AI tools help write the code; I decide what gets built, test it and fix what breaks.
So far it has passed its automated tests against a simulated Mealie; testing on a real
Mealie server is in progress.

## License
[AGPL-3.0](LICENSE)
