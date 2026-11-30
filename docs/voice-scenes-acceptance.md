# Voice Scenes acceptance

## Automated checks (required before merge)

- `uv run pytest` — full supported suite, including Voice Scene registry, templates, catalog sync, backup/restore, and Voice Cold Start regressions.
- Dashboard **Scenes** page loads, saves defaults, previews a template, and creates a custom scene (dry-run).

## Hardware gates (operator-approved window)

| Check | Status |
| --- | --- |
| Direct Scene activation (no Routine) | **PASS** — “Hey Google, activate Amber Mode.” |
| Active Plex non-interruption (`idle_only`) | **PASS** — repeat Routine during bridge-owned playback |
| External non-Plex Cast app non-interruption | **OPEN** |
| Active / paused Cast Group non-interruption | **OPEN** |
| Explicit music Scene phrase (“activate the … scene”) | **OPEN** — test before advertising |

## Migrating from the experimental deployment

Experimental stack (do not merge to production without approval):

- Local image: `plex-cast-bridge:voice-scenes-poc`
- Cloud Run candidate: `plex-google-home-fulfillment-00015-cf8`
- Rollback revision: `plex-google-home-fulfillment-00014-2nj`

Steps for a production candidate:

1. **Back up** `DATA_DIR` (catalog, `voice_scenes.json`, credentials layout).
2. Review `voice_scenes.json`: set `builtin_config.enabled` and per-scene flags intentionally; built-ins default to off on fresh registry files.
3. Deploy a reviewed bridge image and Cloud Run revision; keep Firestore OAuth/link state.
4. Run dry-run scenes first, then disable dry-run per scene after routing checks.
5. Re-run open hardware gates above before promoting traffic.

Do not merge, publish a stable release, or modify the live installation without operator approval.
