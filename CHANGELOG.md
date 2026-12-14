# Changelog

All notable changes to Mealie Companion. Versions follow `v1.2.3`; betas `v1.2.3-beta.1`.

## Unreleased (dev branch)
### Added
- Watches Mealie for new recipes and parses their ingredients with Mealie's own parser
  (`nlp`, `brute` or Mealie's AI parser).
- `Needs review` tag for low-confidence results; undo for every change; dry-run mode.
- Health check, status file and optional alerts (ntfy, webhooks, Apprise).
- Commands: `status`, `dry-run`, `process`, `undo`, `eval parse`, `set-cutoff`, `resume`.
- Container image built by GitHub Actions: `ghcr.io/tinkerhound/mealie-companion`.
- Unraid template.
