# Google Home Voice Presets Proof of Concept — Dynamic Voice Scenes Report

- **Date:** 29 November 2026 (initial POC 28 November 2026)
- **Branch:** `exp/google-home-voice-scenes` (branched off `docs/native-voice-discovery-research` at `76c5ac9`, itself branched cleanly from `main` at `eb0c885ce8e1b698f93fc19de32257484c46569b`)
- **Status:** Offline regression suite verified AND **live operator-approved Cloud Run + Docker hardware trial completed for Gates 1–7 and partial Gate 8** (Nest Hub `Backdrop` idle, active Plex non-interruption, native in-session stop, and **direct Scene activation without a Routine**). External non-Plex app and active Cast Group Gate 8 hardware checks remain open.

### Hardware-verified direct Scene activation (30 November 2026)

- **Verified phrase (no Routine):** *"Hey Google, activate Amber Mode."* — Cloud Run `ActivateScene`, Pub/Sub delivery, local scene resolution, and Cast playback from confirmed Backdrop idle.
- **Routine phrase still works:** *"Hey Google, play plex radio"* via existing Script Editor Routine (`2026-11-30T01:08:53Z`–`01:09:02Z` live playback; `01:25:45Z` active-Plex non-interruption).
- **Music Scene wording (test target, not yet advertised as verified):** *"Hey Google, activate the Plex Discovery scene."*
- **Unsupported:** arbitrary spoken artist searches (for example *"play Pink Floyd using Plex"*).

---

## 1. Executive Summary & Scope Boundary

This proof of concept establishes the architecture and offline implementation for **programmatically managed Google Home Voice Scenes** (`action.devices.types.SCENE` + `action.devices.traits.Scene`) using the existing Cloud Run, Cloud Storage, Firestore, and Pub/Sub infrastructure—without introducing Home Assistant, new GCP resources, custom Cast receivers, or trait spoofing.

> [!IMPORTANT]
> **Scope boundary:** Google Home `SCENE` support enables voice activation of **user-configured, named music presets** (such as *Plex Radio* or an explicitly configured preferred artist preset) from an idle Nest speaker or display. It does **not** enable arbitrary unspoken or unconfigured spoken artist searches (such as *"Hey Google, play Pink Floyd using Plex"*).

### What Was Demonstrated Offline

- A persistent local **Voice Scene Registry** ([`registry.py`](voice_scenes_poc/registry.py)) supporting dynamic creation, renaming, rule editing, enabling/disabling, and soft-deletion of scenes with opaque stable IDs (`plex-scene:<hex>`) and a default cap of 25 synced scenes.
- **Automatic debounced Google Home synchronization** ([`sync.py`](voice_scenes_poc/sync.py)) reusing the existing catalog sanitization and HomeGraph `Request Sync` contract—suppressing unnecessary syncs when only local selection rules or Plex library contents change.
- **Experimental Cloud-to-cloud `SYNC`, `QUERY`, and `EXECUTE` handlers** ([`fulfillment.py`](voice_scenes_poc/fulfillment.py)) that emit `SCENE` devices (`sceneReversible: false`) while leaving all existing `SPEAKER` devices (including `Channel` and `AppSelector`) untouched.
- **Idle-safe local execution** ([`executor.py`](voice_scenes_poc/executor.py)) reusing [`voice_cold_start.py`](../../src/plex_cast_bridge/voice_cold_start.py) Cast inspection, Cast Group membership checks, queue generation checks, Plex connection lifecycle checks, and persistent Pub/Sub message deduplication, defaulting to `dry_run=True`.

---

## 2. Upstream References & Home Assistant Reference Analysis

### Upstream Google Documentation Reviewed

1. **Google Home `Scene` Trait:** [developers.home.google.com/cloud-to-cloud/traits/scene](https://developers.home.google.com/cloud-to-cloud/traits/scene)
   - Defines `action.devices.traits.Scene`, attribute `sceneReversible` (boolean, default `false`), and command `action.devices.commands.ActivateScene` with required boolean parameter `deactivate`.
   - Explicitly notes that `Scene` does not support `ReportState` and that Scene-only integrations are ineligible for certification on their own (our integration also exposes `SPEAKER` devices).
2. **Google Home `SCENE` Device Guide:** [developers.home.google.com/cloud-to-cloud/guides/scene](https://developers.home.google.com/cloud-to-cloud/guides/scene)
   - Documents `SYNC` (`type: action.devices.types.SCENE`), `EXECUTE` (`ActivateScene`), `QUERY`, and `errorCode: functionNotSupported` when unsupported actions are requested.
3. **Google Home Automations `ActivateScene` Command:** [developers.home.google.com/automations/schema/reference/entity/sht_device/activate_scene_command](https://developers.home.google.com/automations/schema/reference/entity/sht_device/activate_scene_command)
   - Documents Script Editor action `device.command.ActivateScene` with required `devices` and `activate: true|false`.
4. **Google Home Automations `OkGoogle` Event:** [developers.home.google.com/automations/schema/reference/entity/assistant/ok_google_event](https://developers.home.google.com/automations/schema/reference/entity/assistant/ok_google_event)
   - Documents starter `assistant.event.OkGoogle` matching `eventData.query.is` without repeating the wake phrase.

### Home Assistant Architectural Reference (Zero Dependency)

Inspected Home Assistant Core's Google Assistant integration (`homeassistant/components/google_assistant/trait.py`, `SceneTrait` at pinned commit `68475ac0d1c833aa395b1b222ee50c9c04be554c`):

- `SceneTrait` exposes `scene`, `script`, and `button` entities using `action.devices.traits.Scene`.
- `sync_attributes()` returns `{}` because none of those trigger-style domains implement a reversible state machine (`sceneReversible` defaults to `false`).
- `execute()` handles `action.devices.commands.ActivateScene` and invokes the target turn-on service (`script.turn_on` / `scene.turn_on`).

Our POC adopts the same clean non-reversible trigger semantics (`sceneReversible: false`, rejecting `deactivate: true` with `functionNotSupported`), implemented natively in Python with zero Home Assistant dependency.

---

## 3. Phase 1–3 Prototype & Offline Verification Summary

### Prototype Modules (`scripts/experiments/voice_scenes_poc/`)

| Module | Responsibility | Production Isolation |
| --- | --- | --- |
| [`registry.py`](voice_scenes_poc/registry.py) | Persistent local `VoiceSceneRegistry`, opaque IDs (`plex-scene:<16-hex>`), conflict/cap/destination validation, `sync_fingerprint()`, and `sanitize_cloud_catalog_with_scenes()`. | Reads [`catalog_store.py`](../../src/plex_cast_bridge/catalog_store.py) & [`speaker_registry.py`](../../src/plex_cast_bridge/speaker_registry.py) helpers only; writes to caller-supplied path. |
| [`sync.py`](voice_scenes_poc/sync.py) | `VoiceSceneSyncCoordinator`: debounced catalog upload + `Request Sync` with failure/retry bookkeeping and fingerprint suppression of local-only changes. | Standalone coordinator wrapping an injected upload callback. |
| [`fulfillment.py`](voice_scenes_poc/fulfillment.py) | `handle_experimental_smart_home_request()`: appends `SCENE` `SYNC`/`QUERY`/`EXECUTE` handling while delegating `SPEAKER` and `DISCONNECT` unchanged to [`smart_home.py`](../../gcp-cloud-run/src/cloud_gateway/smart_home.py). | Zero edits to `gcp-cloud-run/`; `Channel` and `AppSelector` remain intact. |
| [`executor.py`](voice_scenes_poc/executor.py) | `VoiceSceneExecutor`: validates `activate_scene` Pub/Sub messages, enforces Cast UUID, fresh `inspect_cast_session()`, Cast Group clear state, queue generation, Plex connection identity, and `PubSubMessageDeduper`. | Defaults to `dry_run=True` (zero playback side effects); resolves `library_shuffle` and unique `preferred_artist` locally. |

### Privacy Boundary

- **Kept strictly local (`DATA_DIR`):** `selection_type` (`library_shuffle` / `preferred_artist`), `selection_params` (e.g., preferred artist name, `max_tracks`), `safety_policy`, timestamps, and sync error details.
- **Visible to Google Cloud / Google Home:** User-approved `name`, `nicknames`, optional `room_hint`, opaque `scene_id`, `enabled`, and destination speaker ID/name. **Because Google Assistant must recognize the spoken scene name, user-chosen Scene names are necessarily visible to Google.** Users should be informed in the dashboard UI not to include private details in Scene display names if unwanted.

### Offline Test Verification

All offline scenarios in [`tests/test_voice_scenes_poc.py`](../../tests/test_voice_scenes_poc.py) exercise:
- Dynamic creation, persistence across reload, renaming, rule editing, disabling, and soft deletion of two scenes (*Plex Radio* and *Preferred Artist*).
- Conflict rejection against existing scenes and exposed speaker names, Cast Group/unexposed/missing speaker rejection, duplicate ID fail-closed load, and the 25-scene synced cap.
- Debounced synchronization coalescing rapid updates, fingerprint suppression when only `selection_params` or library tracks change, sanitization verification, and unlinked/failed upload handling.
- `SYNC` (`SCENE` + unchanged `SPEAKER` with `Channel`/`AppSelector`), `QUERY` (active/disabled/deleted/mixed), `EXECUTE` (`ActivateScene`, multi-device + mixed speaker/scene requests, `deactivate: true` -> `functionNotSupported`, malformed/non-boolean params, deleted/disabled scenes and destinations, `ActivateScene` rejected on `SPEAKER`).
- Local safety gates: `dry_run=True` no-playback check, `PubSubMessageDeduper` across restarts, Cast UUID mismatch, active/paused external and Plex sessions preserved, active/racing Cast Group blocking, Plex disconnect/swap rejection, queue generation race protection, missing/ambiguous preferred artist rejection without substitution, and malformed/spoofed Pub/Sub rejection.

---

## 4. Dynamic Voice Scene Management Architecture

### 4.1 Persistent Local Scene Registry Schema

Stored atomically in `DATA_DIR/voice_scenes.json` (mode `0600`) or SQLite in production:

| Field | Scope | Notes |
| --- | --- | --- |
| `scene_id` | Local + Cloud | Opaque `plex-scene:<16-hex>` generated once at creation; immutable across renames, rule changes, library refreshes, restarts, backups, and upgrades. |
| `name`, `nicknames` | Local + Cloud | User-approved display name (1–80 chars) and deduplicated synonyms. |
| `enabled`, `google_home_visible` | Local + Cloud | Independent local enablement vs. Google Home `SYNC` visibility (`disabled` scenes stay synced so Google returns `deviceTurnedOff` instead of disappearing). |
| `destination_device_id` | Local + Cloud | Stable speaker `google_home_device_id` (validated non-removed, exposed, and non-group in this POC; group policy can be added later with verified group safety). |
| `room_hint` | Local + Cloud | Optional room hint defaulting to destination speaker's `room_hint`. |
| `selection_type`, `selection_params` | **Local only** | Reusable dynamic selection rule resolved at activation time. |
| `safety_policy` | **Local only** | Default `"idle_only"` (never interrupts any active/paused session or Cast Group). Future production dashboard toggle supports opting a scene into `"idle_or_plex_owned"` (*Allow replacing active Plex playback*), while still never interrupting external non-Plex apps or active Cast Groups. |
| `dry_run` | **Local only** | Default `true` for safe Gate 1–6 routing verification before enabling Cast playback. |
| `created_at`, `updated_at` | **Local only** | UTC ISO-8601 timestamps. |
| `deleted` | Local (+ tombstone) | Soft-delete tombstone prevents ID reuse and lets fulfillment reject stale cloud references cleanly. |
| `sync_status`, `last_sync_error` | **Local only** | `"pending"`, `"synced"`, `"failed"`, `"not_exposed"`, or `"deleted"`. |

### 4.2 Dynamic Scene Recommendation Engine (No Gemini Required)

Recommendations are generated locally for user review—**never auto-exposed to Google Home and never renaming/deleting existing user-approved scenes**:

1. **Zero-dependency / no-index sources (always available when Plex is connected):**
   - **Entire Library Shuffle** (*Plex Radio*): verified non-empty music library.
   - **Existing Plex Playlists**: audio playlists with `leafCount > 0`.
   - **Available Genres / Decades / Artists**: derived from Plex section hubs/tags (`genres`, `decades`, `artists`) with >0 tracks.
   - **Recently Added Music**: `MusicSection.recentlyAdded(libtype=...)` when non-empty.
   - **Recently / Frequently Played & Favorites**: surfaced **only** when verified available and non-empty for the active server/account.
2. **Optional `music_index.sqlite3` sources (when local index is enabled):**
   - **Existing Saved Mixes** (`mixes.py`).
   - **Underplayed / Deep Cuts & Discovery**: `play_count` ascending where `play_count IS NOT NULL`, plus tag-based discovery mixes.
3. **Optional Gemini-assisted recommendations (opt-in only, off by default):**
   - Curates suggested theme/mood presets from locally summarized non-empty genres/moods/decades (following [`mix_ai.py`](../../src/plex_cast_bridge/mix_ai.py) privacy boundaries), returning candidate rule definitions that the user must explicitly name/approve before saving into `VoiceSceneRegistry`.

**Empty/unsupported guard:** Every candidate recommendation checks live/indexed track count > 0 and account/feature availability before being suggested.

### 4.3 Dynamic Activation-Time Selection Rules

A scene stores a **rule**, not a frozen track list, and resolves fresh tracks at activation time:

| Rule Type | Activation-Time Resolution | POC Status |
| --- | --- | --- |
| `library_shuffle` | Bounded random Plex library tracks (`maxresults <= 50`). | **Implemented in POC** |
| `preferred_artist` | Exact case-insensitive unique Plex artist match; bounded shuffled tracks (fails cleanly if missing/ambiguous). | **Implemented in POC** |
| `discover_music` | Underplayed/discovery mix via `MusicSelectionEngine` (local index + similarity). | Planned (schema-ready) |
| `new_music` | Recently added eligible tracks from Plex section. | Planned (schema-ready) |
| `artist_radio` | Explicit artist + verified in-library / metadata-similar artists. | Planned (schema-ready) |
| `genre_radio` | Current library tracks matching genre/mood/decade tags. | Planned (schema-ready) |
| `plex_playlist` / `saved_mix` | Live contents of an explicitly chosen Plex playlist ID or bridge mix ID. | Planned (schema-ready) |

### 4.4 Automatic Google Home Synchronization

Reusing [`catalog_sync.py`](../../src/plex_cast_bridge/catalog_sync.py) and [`gcp-cloud-run/src/cloud_gateway/catalog_sync.py`](../../gcp-cloud-run/src/cloud_gateway/catalog_sync.py):

- **Zero manual relink or Cloud Run redeploy:** Creating, renaming, enabling/disabling, or deleting a Google-Home-visible scene calls `VoiceSceneSyncCoordinator.notify_change()`, which debounces rapid edits (2s default), uploads a sanitized catalog snapshot (`PUT /internal/catalog`), and triggers HomeGraph `devices:requestSync` automatically.
- **No spurious syncs:** `sync_fingerprint()` hashes only `scene_id`, `name`, `nicknames`, `destination_device_id`, `speaker_name`, `room_hint`, and `enabled`. Updating `selection_params` or refreshing Plex library contents leaves the fingerprint unchanged and issues **no** Request Sync.
- **Failure, retry, stale & duplicate handling:**
  - Unlinked account (`request_sync.state == "skipped"`): upload succeeds, scenes remain `"pending"` until OAuth link triggers `reconcile()`.
  - Transient network/HTTP failure: marks scenes `"failed"`, increments `retry_attempt` with exponential backoff (matching `catalog_sync.py`), and surfaces status in the dashboard.
  - Deleted scenes: removed from `voice_scenes` in cloud catalog while retained locally as tombstones so stale Google `EXECUTE`/`QUERY` calls return `deviceNotFound`.
  - Duplicate IDs: rejected fail-closed both in `VoiceSceneRegistry._load_unlocked()` and in `fulfillment._scene_records_index()`.
- **Cap:** Configurable `max_synced_scenes` defaulting to **25**; automatic per-artist scene generation is explicitly forbidden.

---

## 5. Phase 4 — Google Home Automation Examples & Direct vs. Routine UX

See [`google-home-automation.example.yaml`](voice_scenes_poc/google-home-automation.example.yaml) for the complete Script Editor YAML.

```yaml
metadata:
  name: Plex Radio Test
  description: Voice Scene routine mapping a fixed spoken phrase to Plex Radio

automations:
  starters:
    - type: assistant.event.OkGoogle
      eventData: query
      is: play plex radio
  actions:
    - type: device.command.ActivateScene
      devices:
        - Plex Radio - Master Bedroom
      activate: true
```

> [!NOTE]
> **Phrase Verification Status:**
> - **Hardware-observed (via Script Editor Routine):** *"Hey Google, play plex radio"* routed reliably from an idle Nest Hub display through `Plex Radio - Master Bedroom` (`ActivateScene`) to audible Plex playback (`2026-11-30T01:08:53Z`–`01:09:02Z`), and *"Hey Google, stop plex radio"* stopped the active Cast session natively (`2026-11-30T01:28:23Z`).
> - **Hardware-verified direct Scene (no Routine):** *"Hey Google, activate Amber Mode."*
> - **Still UNVERIFIED until tested in an approved window:** Generic template phrases without explicit *"scene"* wording, room-disambiguated phrases, and Preferred Artist Scene presets.

---

## 6. Phase 5 — Controlled Hardware Test Plan & Approval Gate

### Separated Acceptance Gates

| Gate | Description | Status | Observed Evidence (Sanitized) |
| --- | --- | --- | --- |
| **1. Scene SYNC** | Google Home synchronizes the test `SCENE` devices from Cloud Run `SYNC`. | **PASS** | Automatic debounced `PUT /internal/catalog` (`v34`) → HomeGraph `Request Sync` (`accepted`) → `POST /fulfillment` (`200 OK`, `2026-11-29T02:01:01Z`). Confirmed `SCENE` devices do not appear in the main Devices tab; they appear in Script Editor / Automations. |
| **2. Automation visibility** | The synced `SCENE` appears as an actionable device in Google Home Routines / Script Editor. | **PASS** | `Plex Radio - Master Bedroom` appeared in Google Home Web Script Editor autocomplete under `device.command.ActivateScene` and passed Validate/Save. |
| **3. Spoken activation reaches Cloud Run** | Spoken phrase triggers Cloud Run `/fulfillment`. | **PASS** | Spoken *"Hey Google, play plex radio"* on the Nest Hub display triggered `POST /fulfillment` (`action.devices.EXECUTE`) at `2026-11-29T02:44:50Z` (dry-run) and `2026-11-30T01:08:53Z` (live). |
| **4. Expected `EXECUTE` payload** | `EXECUTE` targets exact `plex-scene:<id>` with `ActivateScene` (`deactivate: false`). | **PASS** | Cloud Run logged `Publishing activate_scene for scene 'plex-scene:9b89ff1b94e85845' to device 'plex-jukebox:Master Bedroom'`. |
| **5. Existing Pub/Sub delivery** | Existing Pub/Sub subscription delivers `activate_scene` message to local subscriber. | **PASS** | Bridge received `action=activate_scene` ~1.1s after Cloud Run receipt (`01:08:54.517Z`). |
| **6. Local preset resolution** | `VoiceSceneExecutor` resolves expected tracks safely. | **PASS** | With `dry_run=true`, read-only `inspect_scene_cast_session` confirmed `idle` on Nest Hub Backdrop (`E8C28D3C`) and returned `status="dry_run_ready"`, `track_count=15` with zero Cast playback. |
| **7. Audible playback from idle** | Confirmed-idle Nest plays resolved selection at safe volume. | **PASS** | After flipping `dry_run=false` (`sync.status="unchanged"`, no extra `Request Sync`), spoken *"Hey Google, play plex radio"* transitioned Cast `idle` → `buffering` → `playing` (`01:09:02Z`, ~8.6s end-to-end) with user-confirmed audible playback. |
| **8. Safety non-interruption** | Active Plex, external Cast app, and active Cast Group playback are never interrupted. | **Partial PASS** | **Active Plex:** Repeating *"Hey Google, play plex radio"* during active playback (`01:25:45Z`) logged `voice scene skipped: plex_active` in ~197ms with zero queue replacement. **External app & active Cast Group:** Not yet tested on physical hardware. |

### Hardware Findings During Live Trial (`2026-11-29` / `2026-11-30 UTC`)

1. **Nest Hub Ambient Screen (`Backdrop`) & Idle Cast Group:**
   - The first dry-run voice attempt (`2026-11-29T02:44:57Z`) reached the local bridge and safely returned `voice scene skipped: indeterminate` because an idle Nest Hub sits in Google's **Backdrop** app (`appId: "E8C28D3C"`, `isIdleScreen: true`, no `isStandBy` key, no `urn:x-cast:com.google.cast.media` namespace), and an idle Cast Group returns `RECEIVER_STATUS` with no `applications` key.
   - Commit `15aea69` added `inspect_scene_cast_session()` in [`voice_scenes.py`](../../src/plex_cast_bridge/voice_scenes.py) to recognize `E8C28D3C` with `isIdleScreen: true` (and no media namespace) plus fresh Cast Group `RECEIVER_STATUS` checks, while staying fail-closed on active/unknown apps or disconnected groups.
2. **In-Session Stop Without `sceneReversible`:**
   - Saying *"Hey Google, stop plex radio"* during playback (`2026-11-30T01:28:23Z`) ended the active Cast session (`Cast status: session ended`) via Google Cast's native on-device transport handling with zero Cloud Run `/fulfillment` hit—confirming `sceneReversible: false` does not prevent stopping playback by voice.

### Execution & Rollback Governance

> [!NOTE]
> **Approved Candidate Deployment Status:** With operator authorization, the candidate Cloud Run revision (`plex-google-home-fulfillment-00015-cf8`, built with `scripts/cloud_run_upgrade.py` preflight/apply preserving Firestore link state and OAuth tokens) and local Docker image (`plex-cast-bridge:voice-scenes-poc` with pre-upgrade backup) were deployed for Gates 1–8 verification. Production `main` remains untouched at `eb0c885`.

1. **Stage A — Dry-Run Routing Verification (`dry_run=True`, zero playback possible):**
   - Verified Gates 1–6 first while `dry_run=True` was active so no Cast playback could occur.
2. **Stage B — Controlled Live Playback (operator-approved):**
   - Flipped `dry_run=False` for `plex-scene:9b89ff1b94e85845` without triggering `Request Sync` and verified Gate 7 + active-Plex Gate 8 on the target Nest Hub display; external-app and active-Cast-Group Gate 8 tests remain pending.
3. **Rollback Procedure (when restoring pre-experiment production):**
   - **Cloud Run:** Re-point traffic via `scripts/cloud_run_upgrade.py` to the recorded pre-experiment digest (`@sha256:b031060eee3118cf2a7a4747102a37707c0de6b477827b3945f1cbd769f81e7f`, revision `plex-google-home-fulfillment-00014-2nj`).
   - **Local Docker:** Restore the pre-experiment `docker-compose.yml` image without modifying `DATA_DIR`, delete/hide test scenes if desired, and let debounced sync update HomeGraph without relinking Google Home.

---

## 7. Exact Production Integration Requirements

Only after hardware Gates 1–8 pass and the operator approves merging:

1. **`src/plex_cast_bridge/voice_scenes.py` (new):** Productionize `VoiceSceneRegistry`, recommendation generator, and activation-time resolver (wired into `MusicSelectionEngine`).
2. **`src/plex_cast_bridge/catalog_store.py`:** Extend `sanitize_cloud_catalog()` to strip `LOCAL_ONLY_SCENE_KEYS` and attach sanitized `voice_scenes`; update `_maybe_schedule_google_home_push()` to combine speaker + scene sync fingerprints.
3. **`gcp-cloud-run/src/cloud_gateway/smart_home.py`:** Add `build_scene_sync_devices()`, `SCENE` `QUERY` status, and `ActivateScene` `EXECUTE` parsing publishing `{"action": "activate_scene", ...}` (while keeping existing `SPEAKER` devices intact until a separate decision retires fake `Channel` artist lists).
4. **`src/plex_cast_bridge/pubsub_worker.py` & `startup_lifecycle.py`:** Add `"activate_scene"` to `VALID_ACTIONS`, validate `scene_id` + `device_id` (rejecting forbidden transport/query keys), and dispatch to `VoiceSceneExecutor` / `VoiceColdStart` shared safety core.
5. **Dashboard API & UI (`src/plex_cast_bridge/` routes & `templates/dashboard.html`):** Expose `/api/scenes` CRUD, `/api/scenes/recommendations`, and `/api/scenes/{id}/test` (dry-run preview).

---

## 8. Remaining Platform Limitations

- **No arbitrary spoken artist/discovery queries from idle Nest mic:** Google Home Scenes only trigger pre-synced, user-named presets (and optional Routine phrases).
- **Scene names visible to Google:** User-approved display names and nicknames must be uploaded in `SYNC` for voice matching; selection rules remain local.
- **Non-reversible trigger semantics:** `sceneReversible: false` avoids accidental stops of external playback, so *"deactivate <Scene>"* is rejected (`functionNotSupported`); users stop playback with standard speaker transport commands (*"Hey Google, stop Master Bedroom Plex"*).
- **Scene-only certification limit:** Google docs disallow public certification for Scene-only integrations (mitigated here because `SPEAKER` devices are present and this project targets personal `[test]` links).
- **Inactive Cast media namespace & Cast Group hardware validation:** Connected Nest devices with inactive media namespaces remain `indeterminate` under [`voice_cold_start.py`](../../src/plex_cast_bridge/voice_cold_start.py), and physical static/dynamic/overlapping Cast Group safety still requires live hardware acceptance per [`docs/voice-cold-start-acceptance.md`](../../docs/voice-cold-start-acceptance.md).
- **Bounded count (25 default):** Keeping synced scenes <= 25 prevents `SYNC` bloat and voice-recognition collisions.

---

## 9. Proposed Future Dashboard & Data Model Design

### Data Model (`DATA_DIR/voice_scenes.json` or SQLite `voice_scenes` table)

- `scene_id` (`TEXT PRIMARY KEY`, `plex-scene:<hex>`)
- `name` (`TEXT NOT NULL`), `nicknames` (`JSON`)
- `enabled` (`BOOLEAN`), `google_home_visible` (`BOOLEAN`), `deleted` (`BOOLEAN`)
- `destination_device_id` (`TEXT NOT NULL`), `room_hint` (`TEXT`)
- `selection_type` (`TEXT NOT NULL`), `selection_params` (`JSON NOT NULL`)
- `safety_policy` (`TEXT NOT NULL DEFAULT 'idle_only'` — `'idle_only'` or `'idle_or_plex_owned'`), `dry_run` (`BOOLEAN NOT NULL DEFAULT 1`)
- `created_at`, `updated_at`, `sync_status`, `last_sync_error`

### Voice Scenes Dashboard Section (Zero YAML/Code Editing)

1. **Recommended Scenes Panel:** Cards generated locally from Plex playlists, genres, decades, top/recent/favorite/underplayed rules (plus optional Gemini suggestions), each with *"Approve & Name"* -> opens prefilled Scene modal.
2. **Custom Scenes Table:** Lists user-created scenes with **Enable/Disable** toggle, **Show in Google Home** toggle, **Allow replacing active Plex playback** toggle (`safety_policy`: `idle_only` vs. `idle_or_plex_owned` — **never** interrupts external non-Plex Cast apps or active Cast Groups), **Rename**, **Duplicate**, **Delete**, **Destination Speaker** selector, **Music-Selection Config** (`library_shuffle`, `preferred_artist`, and future rule types), **Sync Status** badge (`synced` / `pending` / `failed` + retry button), and **Test Selection (No Playback)** dry-run button displaying resolved tracks/count.
3. **Suggested Spoken Phrases & Optional Routines Helper:** Displays the synced Google Home label (e.g., `Plex Radio - Master Bedroom`), direct phrases (*"Activate Plex Radio"* — marked unverified until tested), and copy-ready optional Google Home Routine / Script Editor guidance for personalized *"Play …"* phrasing without requiring users to edit code or YAML for normal scene management.
