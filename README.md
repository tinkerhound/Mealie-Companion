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

## How this is built
AI tools help write the code; I decide what gets built, test it and fix what breaks.
So far it has passed its automated tests against a simulated Mealie; testing on a real
Mealie server is in progress.

## License
[AGPL-3.0](LICENSE)
