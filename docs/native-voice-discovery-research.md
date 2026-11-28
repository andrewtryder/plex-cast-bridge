# Native Nest Voice Music Discovery — Research Findings

- **Research snapshot:** 28 November 2026
- **Bridge baseline commit:** `eb0c885ce8e1b698f93fc19de32257484c46569b`
- **Scope:** Research-only assessment. No production code edits, new cloud resources, Cast receiver registrations, live deployments, or hardware playback runs were performed for this report.

---

## 1. Executive Verdict & Supported vs. Unsupported Integration Paths

### Primary Question Verdict

**No.** There is currently no supported, self-service developer route that allows an open-source, self-hosted Plex music bridge (with private, per-installation libraries) to receive arbitrary spoken artist, album, song, genre, mood, or music-discovery requests directly from the built-in microphone of an idle Google Nest speaker or display (comparable to Spotify or YouTube Music) without Home Assistant.

### Exact Platform Restrictions

1. **Native Nest spoken-media dispatch is closed to partner-onboarded music providers:** Requests such as *"Hey Google, play Pink Floyd using Plex"*, *"Hey Google, play some DJ Shadow on Master Bedroom Plex"*, or *"Hey Google, play music similar to Radiohead"* are routed by Google Assistant / Gemini for Home through Google's closed **Media Actions / Music Provider Partner** pipeline. That pipeline requires formal Google Business Development onboarding, Google-ingested catalog feeds (e.g., `ListenAction`), centralized OAuth account linking, and partner-linked Cast entity resolution. Legacy Conversational Actions (Actions on Google) have been deprecated and sunsetted. **Gemini for Home** expands natural-language understanding for already-onboarded providers (such as YouTube Music and Spotify) and adds Google Home APIs/automations for smart-home devices, but does **not** open self-hosted music provider registration on Nest speakers.
2. **Smart Home Cloud-to-cloud is device control, not arbitrary media search:** Our existing Google Home integration ([`smart_home.py`](../gcp-cloud-run/src/cloud_gateway/smart_home.py)) models `action.devices.types.SPEAKER` devices. Independent hardware trials documented in [voice_cold_start_report.md](../scripts/experiments/voice_cold_start_report.md) confirmed that spoken artist requests are rejected upstream by Google before any `action.devices.EXECUTE` reaches our Cloud Run gateway (logs showed `action.devices.QUERY` only, or no fulfillment traffic at all), whereas `resume` and `start` reached the bridge and demonstrated opt-in Voice Cold Start on a confirmed-idle Nest display.
3. **Custom Cast Web Receivers and the native Plex receiver (`9AC194DC`) do not grant Assistant routing:** Registering a Custom Web Receiver App ID enables sender-initiated casting and Command and Control (CaC) Tool simulation, plus standard in-session transport voice controls once a media session is already playing. Neither a custom receiver nor Plex's own `9AC194DC` receiver makes Google Assistant dispatch idle spoken artist searches from a Nest microphone.

### Closest Achievable Supported Alternatives

1. **Built-in Nest microphone (zero new GCP resources):** User-configured named playback presets exposed legitimately as `action.devices.types.SCENE` devices with `action.devices.traits.Scene` (`ActivateScene`), paired with optional user-defined Google Home Routines / Automations Script Editor rules so natural phrases (e.g., *"Hey Google, play Classic Rock"*) trigger the preset, alongside existing per-speaker Voice Cold Start (`resume` / `start`) and standard Cast in-session voice transport controls (`pause`, `next`, `previous`, `seek`, `shuffle`, `repeat`).
2. **Provider-independent discovery layer (works without Gemini):** A local `MusicSelectionEngine` combining exact disambiguated Plex matching, in-library similarity (`music_index.sqlite3` tags/years/play counts + Plex tags), open MusicBrainz + ListenBrainz / optional Last.fm metadata, optional opt-in Gemini ranking, a local wanted-music list, and explicitly authorized Lidarr or external streaming handoff.
3. **Arbitrary spoken music discovery outside the Nest microphone (no Home Assistant):** Optional standalone voice entry points — phone/watch OS Shortcuts, an HTTPS dashboard microphone client, or a standalone `openWakeWord` + `whisper.cpp` / `faster-whisper` voice satellite — targeting the bridge's `MusicSelectionEngine` API directly.

### Supported vs. Unsupported Integration Paths

| Integration path | Status | Evidence & platform reality |
| --- | --- | --- |
| Smart Home Cloud-to-cloud `SPEAKER` transport (`pause`, `resume`, `next`, `previous`, `stop`, `volume`, `mute`) + opt-in Voice Cold Start (`resume`/`start`) | **Supported** (verified baseline) | Live hardware trials in [voice_cold_start_report.md](../scripts/experiments/voice_cold_start_report.md) confirmed Cloud Run → Pub/Sub → local bridge → Default Media Receiver (`CC1AD845`) playback for `resume`/`start` and transport controls. |
| Smart Home Cloud-to-cloud `SCENE` presets (`ActivateScene`) + user Google Home Routines / Script Editor | **Supported** (needs isolated POC) | Documented Google Home trait (`action.devices.traits.Scene`) and Automations schema; reuses existing Cloud Run, Firestore, Cloud Storage, and Pub/Sub stack with zero new GCP resources. |
| Active Cast Web Receiver voice transport commands (`PLAY`, `PAUSE`, `STOP`, `NEXT`, `PREVIOUS`, `SEEK`, `SHUFFLE`, `REPEAT`, `USER_ACTION`) | **Supported while session is active** | Documented in Google Cast Web Receiver Core Features; applies only after a Cast media session is already running, and cannot initiate arbitrary catalog search from idle. |
| Standalone non-Nest voice entry points (iOS/Android Shortcuts, HTTPS PWA mic, standalone `openWakeWord` + Whisper satellite) | **Supported** (separate from Nest mic) | Bypasses Google Assistant's closed music-provider gate by sending transcribed text directly to the bridge over authenticated local/VPN HTTP; requires no Home Assistant. |
| Fake `Channel` / `AppSelector` artist lists on `SPEAKER` | **Unsupported semantics / unreliable** | `Channel` is not a recommended trait for `action.devices.types.SPEAKER`; hardware trials showed arbitrary artist queries failed upstream before reaching `selectChannel` or `appSearch`. |
| Google Assistant Media Actions / Default Music Provider onboarding for private self-hosted libraries | **Unsupported / partner-gated** | Requires formal Google BD partnership, centralized crawlable `ListenAction` catalog feeds, and centralized OAuth/SLAs; structurally incompatible with per-user LAN Plex servers. |
| Privately registered Cast Web Receiver receiving real Assistant `LOAD` / `LOAD_BY_ENTITY` from idle Nest | **Unsupported without provider onboarding** | Cast SDK Developer Console registration allows sender casting and CaC Tool simulation only; Google Assistant will not dispatch idle voice `LOAD_BY_ENTITY` to an unonboarded receiver. |
| Legacy Conversational Actions (Actions on Google) | **Deprecated & sunsetted** | Retired by Google; excluded by design and constraint. |
| Unsupported transcript interception / Nest mic hijacking | **Unsupported** | Not exposed by Nest hardware or Google Home APIs; excluded. |

---

## 2. Current Upstream Documentation & Pinned Source References

### Local Repository Evidence & Modules

- Roadmap & prior assessments: [playback-feature-roadmap.md](playback-feature-roadmap.md)
- Voice Cold Start user guide & acceptance plan: [voice-cold-start.md](voice-cold-start.md), [voice-cold-start-acceptance.md](voice-cold-start-acceptance.md)
- Live Voice Cold Start hardware experiment: [voice_cold_start_report.md](../scripts/experiments/voice_cold_start_report.md)
- Native Plex Cast receiver experiment & Jellyfin study: [native_plex_receiver_report.md](../scripts/experiments/native_plex_receiver_report.md)
- Music index & technical architecture: [music-index.md](music-index.md), [technical-reference.md](technical-reference.md)
- Google Home Developer Console notes: [ANALYSIS.md](setup/grok-bot-home-console-2026-11-08/ANALYSIS.md)
- Cloud gateway & bridge source inspected:
  - [`smart_home.py`](../gcp-cloud-run/src/cloud_gateway/smart_home.py)
  - [`voice_cold_start.py`](../src/plex_cast_bridge/voice_cold_start.py)
  - [`pubsub_worker.py`](../src/plex_cast_bridge/pubsub_worker.py)
  - [`speaker_queue.py`](../src/plex_cast_bridge/speaker_queue.py)
  - [`ai_router.py`](../src/plex_cast_bridge/ai_router.py)
  - [`mix_ai.py`](../src/plex_cast_bridge/mix_ai.py)
  - [`plex_resolution.py`](../src/plex_cast_bridge/plex_resolution.py)
  - [`mixes.py`](../src/plex_cast_bridge/mixes.py)
  - [`music_index.py`](../src/plex_cast_bridge/music_index.py)

### Pinned Open-Source Architectural References

> [!IMPORTANT]
> **License boundary:** Jellyfin Chromecast is licensed under **GPL-2.0**. All references below are architectural studies only; no GPL implementation code has been or may be copied into this MIT-licensed repository.

- **Home Assistant Core** (commit [`68475ac0d1c833aa395b1b222ee50c9c04be554c`](https://github.com/home-assistant/core/tree/68475ac0d1c833aa395b1b222ee50c9c04be554c/homeassistant/components)): `plex/cast.py`, `plex/media_browser.py`, `plex/media_search.py`, `plex/media_player.py`, `cast/media_player.py`, `cast/discovery.py`, `google_assistant/trait.py`.
- **Jellyfin Chromecast Receiver** (GPL-2.0, commit [`c2677827f830d905b5dee95315928086a3b264af`](https://github.com/jellyfin/jellyfin-chromecast/tree/c2677827f830d905b5dee95315928086a3b264af)): `src/components/maincontroller.ts`, `playbackManager.ts`, `commandHandler.ts`, `codecSupportHelper.ts`, `deviceprofileBuilder.ts`, `jellyfinActions.ts`, `CONTRIBUTING.md`.
- **PlexAPI `4.18.3`** (matching `uv.lock`): [github.com/pkkid/python-plexapi/tree/4.18.3/plexapi](https://github.com/pkkid/python-plexapi/tree/4.18.3/plexapi)
- **PyChromecast `14.1.1`** (matching `uv.lock`): [`controllers/plex.py`](https://github.com/home-assistant-libs/pychromecast/blob/14.1.1/pychromecast/controllers/plex.py), [`controllers/media.py`](https://github.com/home-assistant-libs/pychromecast/blob/14.1.1/pychromecast/controllers/media.py), [`controllers/multizone.py`](https://github.com/home-assistant-libs/pychromecast/blob/14.1.1/pychromecast/controllers/multizone.py)

### Upstream Google & Metadata API Documentation

- **Google Cast Command and Control (CaC) Tool:** [developers.google.com/cast/docs/debugging/cac_tool](https://developers.google.com/cast/docs/debugging/cac_tool) and live tool [casttool.appspot.com/cactool/](https://casttool.appspot.com/cactool/)
- **Google Cast Web Receiver:**
  - Core Features (voice commands, `credentials`, `credentialsType === 'cloud'`, `supportedMediaCommands`, `enforceSupportedCommands`): [developers.google.com/cast/docs/web_receiver/core_features](https://developers.google.com/cast/docs/web_receiver/core_features)
  - Basic Web Receiver & Lifecycle (`CastReceiverOptions`, `disableIdleTimeout`, `maxInactivity`, last-sender termination): [developers.google.com/cast/docs/web_receiver/basic](https://developers.google.com/cast/docs/web_receiver/basic)
  - Registration ($5 developer fee, dev devices vs. publishing): [developers.google.com/cast/docs/registration](https://developers.google.com/cast/docs/registration)
  - Cast for Audio Devices (audio-only flag, memory/volume rules): [developers.google.com/cast/docs/audio](https://developers.google.com/cast/docs/audio)
  - Stream Transfer & Dynamic Expansion: [developers.google.com/cast/docs/web_receiver/stream_transfer](https://developers.google.com/cast/docs/web_receiver/stream_transfer)
  - CAF API Reference (`PlaybackConfig`, `Controls`, `BrowseContent`, `UserActionRequestData`): [developers.google.com/cast/docs/reference/web_receiver/cast.framework.PlaybackConfig](https://developers.google.com/cast/docs/reference/web_receiver/cast.framework.PlaybackConfig)
- **Google Assistant Media Actions & Schema:** [developers.google.com/actions/media](https://developers.google.com/actions/media), Schema.org [`ListenAction`](https://schema.org/ListenAction)
- **Google Home Cloud-to-cloud & Automations:**
  - `SPEAKER` device guide: [developers.home.google.com/cloud-to-cloud/guides/speaker](https://developers.home.google.com/cloud-to-cloud/guides/speaker)
  - Traits: [`Scene`](https://developers.home.google.com/cloud-to-cloud/traits/scene), [`Modes`](https://developers.home.google.com/cloud-to-cloud/traits/modes), [`MediaState`](https://developers.home.google.com/cloud-to-cloud/traits/mediastate), [`TransportControl`](https://developers.home.google.com/cloud-to-cloud/traits/transportcontrol), [`AppSelector`](https://developers.home.google.com/cloud-to-cloud/traits/appselector)
  - Script Editor (`device.command.ActivateScene`): [developers.home.google.com/automations/schema/reference/entity/sht_device/scene_activate_command](https://developers.home.google.com/automations/schema/reference/entity/sht_device/scene_activate_command)
- **Open Music Metadata & Optional Integrations:**
  - MusicBrainz API & Rate Limiting: [musicbrainz.org/doc/MusicBrainz_API](https://musicbrainz.org/doc/MusicBrainz_API) and [musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting)
  - ListenBrainz Labs Similar Artists: [labs.api.listenbrainz.org/](https://labs.api.listenbrainz.org/)
  - Last.fm `artist.getSimilar`: [last.fm/api/show/artist.getSimilar](https://www.last.fm/api/show/artist.getSimilar)
  - Lidarr API v1: [lidarr.audio/docs/api/](https://lidarr.audio/docs/api/)

---

## 3. Investigation 1 — Google Cast Voice Casting (CaC Entity-Based Feasibility)

### How Assistant Resolves a Spoken Media Request into a Receiver & Entity

When a user speaks a media request to an Assistant/Gemini-enabled Nest speaker (e.g., *"Hey Google, play Pink Floyd on Spotify"*), Google does **not** forward raw speech or unparsed artist text to arbitrary Cast receivers:

1. **Upstream NLU & Provider Resolution:** Google's speech and media understanding pipeline matches the request against **onboarded media providers** (based on explicit service mention or the user's configured default music provider) and resolves the request against Google's ingested catalog feed for that partner to obtain a partner media identifier (`entity`).
2. **Account-Linked Credentials:** Google retrieves the user's OAuth-linked credentials for that partner service.
3. **Cast Launch & CaC `LOAD` Delivery:** Google Cast launches the partner's registered receiver application ID on the target Nest device and sends a Command and Control (CaC) `LOAD` (or `LOAD_BY_ENTITY`) request containing `loadRequestData.media.entity`, `loadRequestData.credentials`, and `loadRequestData.credentialsType === 'cloud'`.
4. **Receiver Interception:** Inside the partner's Cast Web Receiver, `playerManager.setMessageInterceptor(cast.framework.messages.MessageType.LOAD, ...)` detects `media.entity` and `credentialsType === 'cloud'`, resolves the entity against the partner's backend into a streamable `contentUrl` / `contentId`, and starts playback.

### Direct Answers to Investigation 1 Questions

| Question | Finding | Technical basis |
| --- | --- | --- |
| Can a privately registered Cast receiver receive real Assistant-generated `LOAD` requests? | **No.** | Cast SDK Developer Console registration only authorizes sender-initiated Cast launches and CaC Tool debugging on developer-whitelisted devices. It does not register an Assistant voice provider or expose a catalog entity namespace to Google NLU. |
| Is provider onboarding mandatory? | **Yes.** | Without Google Media Actions / partner onboarding (catalog feed ingestion + cloud OAuth linking + App ID association), Assistant cannot map *"using Plex"* or an artist name to a custom receiver or populate `media.entity` and `credentials`. |
| Does an already-running receiver change available voice interactions? | **Yes, for in-session transport controls only.** | Once any Cast Web Receiver (DMR, native Plex, or custom) holds an active media session, Assistant routes standard media controls to the receiver's `PlayerManager`: `PLAY`/`RESUME`, `PAUSE`, `STOP`, `NEXT`, `PREVIOUS`, `SEEK` (absolute/relative), `REPEAT_*`, `SHUFFLE`, `PLAY_AGAIN`, `PLAYBACK_RATE`, captions, and `USER_ACTION` (`LIKE`/`DISLIKE`/`FOLLOW`/`UNFOLLOW`) as declared in `supportedMediaCommands` (enforced via `CastReceiverOptions.enforceSupportedCommands`). It still cannot perform arbitrary new artist/discovery searches against Plex. |
| Does the native Plex receiver (`9AC194DC`) support relevant voice-casting behavior? | **No idle voice-casting from Nest.** | Plex (`9AC194DC`) is not a native Google Home/Nest music provider. PyChromecast `14.1.1` `PlexController` and Home Assistant `plex/cast.py` show sender-initiated `PlayQueue` casting; once active, standard Cast transport controls apply. Physical hardware behavior on our Nest Hub remains tabled/untested ([native_plex_receiver_report.md](../scripts/experiments/native_plex_receiver_report.md)). |
| Can simulated CaC requests be tested independently? | **Yes.** | Google's browser-based **Command and Control (CaC) Tool** (`https://casttool.appspot.com/cactool/`) sends simulated `LOAD` and `LOAD_BY_ENTITY` payloads with arbitrary `entity` and `credentials` strings directly to a registered receiver App ID on a developer device. |

### Critical Boundary: Simulated CaC Tool vs. Real Google Spoken Dispatch

| Dimension | Simulated CaC Tool (`casttool.appspot.com/cactool/`) | Real Spoken Requests via Nest Built-In Mic |
| --- | --- | --- |
| **Trigger mechanism** | Developer manually enters App ID, `entity`, and `credentials` in a web UI. | End-user says *"Hey Google, play Pink Floyd using Plex"* to an idle Nest speaker/display. |
| **Provider onboarding required?** | **No** (works with an unpublished dev App ID on a registered test Cast device). | **Yes** (requires Google partner onboarding, catalog feed ingestion, and OAuth linking). |
| **What a passing test proves** | Only that your receiver JS parses `loadRequestData.media.entity` and `credentials` once a `LOAD` message arrives. | Proves Google's NLU, provider router, and Cast launch pipeline dispatch real user speech to your receiver. |
| **Risk of false conclusion** | **High if conflated:** Passing CaC Tool simulation provides **zero evidence** that Google Assistant will ever route real spoken requests to the bridge or a custom receiver. | Directly tested in [voice_cold_start_report.md](../scripts/experiments/voice_cold_start_report.md) and observed failing upstream for arbitrary artists. |

---

## 4. Investigation 2 — Media-Provider Registration & Eligibility Findings

### Current Landscape: Media Actions, Android MediaSession, and Gemini for Home

1. **Google Assistant Media Actions (`developers.google.com/actions/media` & `ListenAction`):**
   - Historically allowed approved audio partners to supply structured UTF-8 JSON catalog feeds using Schema.org types such as `ListenAction` (`@id`, `url`, `urlTemplate` deep links) hosted on HTTPS storage for Google's ingestion crawler, paired with OAuth account linking and Cast/Android fulfillment.
   - This was never an open self-service console for arbitrary developers; feed review and production activation required an assigned Google Business Development or Media Actions partner operations contact.
   - Broader third-party **Conversational Actions** (custom webhook voice apps under Actions on Google) were sunsetted, and the Actions Console itself now redirects Smart Home developers to the **Google Home Developer Console** (confirmed locally in [ANALYSIS.md](setup/grok-bot-home-console-2026-11-08/ANALYSIS.md)).
2. **Android Media Apps (`MediaSession` / `ACTION_PLAY_FROM_SEARCH`):**
   - For Android mobile, Android Auto, Android Automotive OS, and Android TV, Google Assistant dispatches *"play [query] in [App Name]"* locally via Android `MediaSession` / Media3 callbacks (`onPlayFromSearch`).
   - This path binds to an installed Android application on that device; it does **not** apply to headless Google Nest speakers or Nest Hub displays running Cast firmware.
3. **Gemini for Home (2025–2026 rollout):**
   - Gemini for Home replaces legacy Google Assistant NLU on Nest speakers and displays with conversational language understanding (supporting descriptive mood/context queries like *"play something chill"* or compound commands).
   - However, third-party music streaming still routes through Google's vetted music-provider ecosystem (e.g., YouTube Music, Spotify). Community and Plex ecosystem status confirms that neither Plex nor self-hosted servers (such as Jellyfin or Plex Cast Bridge) gain native Nest voice search under Gemini for Home; Google Home APIs and Automations target smart-home device traits, not open music-catalog ingestion.

### Why an Open-Source, Self-Hosted Private-Library Service Does Not Qualify

Plex Cast Bridge is structurally incompatible with Google's media-provider onboarding model across five independent dimensions:

1. **Partner-gated commercial onboarding:** Media-provider integration requires formal Google Business Development approval and partner operations review; no self-service public registration workflow exists.
2. **Centralized, crawlable catalog feed requirement:** Google's Media Actions architecture expects a centralized provider catalog feed (`ListenAction` entities) that Google indexes to resolve spoken artist, album, and track names before dispatching playback. An open-source bridge running on a user's private LAN has no shared global catalog, and submitting private library inventories or credentials to Google is explicitly undesirable and prohibited by our privacy design.
3. **Multi-tenant cloud identity and SLA assumptions:** Provider onboarding assumes a single internet-reachable, centrally operated cloud service with standardized OAuth linking, uptime SLAs, and content-licensing attestations—not thousands of independent home servers behind residential NATs.
4. **Commercial precedent (Plex Inc.):** Even Plex Inc.—which operates centralized `plex.tv` authentication and a published Cast Web Receiver (`9AC194DC`)—does not offer native Google Nest built-in microphone music search.
5. **Available developer support channels:**
   - **Google Home Developer Console / Issue Tracker:** For Cloud-to-cloud Smart Home traits, `[test]` integrations, Works with Google Home certification, and Home APIs.
   - **Google Cast SDK Developer Console:** For Web Receiver App ID registration ($5 fee) and Cast SDK issues.
   - **Google Business Development / Media Partner intake:** For commercial streaming services seeking Media Actions onboarding—not applicable to personal open-source self-hosted bridges.

---

## 5. Investigation 3 — Configurable Voice Presets Architecture (Zero New GCP Resources)

### Capability Comparison in the Existing Cloud-to-cloud Framework

We can support user-configurable named playback presets on the existing Nest built-in microphone using **legitimate Google Home Smart Home traits** and **zero new GCP resources**:

| Mechanism | Google Home schema | Voice UX & Routine compatibility | Assessment |
| --- | --- | --- | --- |
| **`SCENE` virtual devices** (**Recommended**) | `type: action.devices.types.SCENE`, `trait: action.devices.traits.Scene`, `attributes: { "sceneReversible": false }` | Direct: *"Hey Google, activate Classic Rock"*, *"Start Plex Radio"*, *"Start Favorites in the Master Bedroom"*. With a user Routine / Script Editor: *"Hey Google, play Classic Rock"*. | Clean 1:1 semantic fit for named presets. `ActivateScene` is explicitly supported in Google Home Routines and Automations Script Editor (`device.command.ActivateScene`). Note: Google docs state Scene-only integrations cannot be publicly certified on their own, which is fine because we already expose `SPEAKER` devices and target personal `[test]` links. |
| **User Google Home Routines / Script Editor** (**Recommended companion**) | Native Google Home app Personal/Household Routines or YAML Script Editor calling `ActivateScene` | Bridges natural *"Hey Google, play <Preset>"* or *"Hey Google, find some new music"* directly to a bridge `SCENE` without any cloud trait hacks. | Zero code or GCP change; gives users exact control over spoken phrases on their Nest speakers. |
| **`Modes` trait on `SPEAKER`** (Secondary) | `action.devices.traits.Modes` (`SetModes`) | *"Set Master Bedroom Plex preset to Classic Rock."* | Valid Cloud-to-cloud trait, but awkward phrasing for music selection and semantically designed for appliance modes (wash cycles, fan modes). |
| **Current `Channel` / `AppSelector` artist injection** (**Retire / Do Not Expand**) | `availableChannels` & `availableApplications` in [`smart_home.py`](../gcp-cloud-run/src/cloud_gateway/smart_home.py#L118-L156) | Attempted to expose library artists/themes as TV channels and genres/themes as apps. | `Channel` is **not** a recommended trait for `action.devices.types.SPEAKER`; live hardware trials in [voice_cold_start_report.md](../scripts/experiments/voice_cold_start_report.md) failed to reliably reach `selectChannel` or `appSearch`. Should be deprecated in favor of explicit `SCENE` presets rather than spoofing artists as fake TV channels/apps. |

### Zero-New-GCP-Resources Data Flow

All preset capabilities fit inside the existing Cloud Run + Cloud Storage + Firestore + Pub/Sub architecture:

```text
User configures presets on local dashboard (e.g. "Classic Rock" -> speaker + selection rule)
   │
   ├─► Local DATA_DIR/catalog.json stores full preset rule (speaker UUID, mix/playlist/radio/seed)
   │
   └─► Existing catalog push strips private rules and uploads sanitized `presets` metadata to GCS:
         { "id": "preset:<opaque_uuid>", "name": "Classic Rock", "nicknames": [...],
           "speaker_device_id": "<stable_speaker_id>", "roomHint": "Master Bedroom" }
         (NO Plex tokens, URLs, or full music library lists uploaded)
   │
   ▼
Google Home SYNC ──► Cloud Run smart_home.py emits:
   • Existing SPEAKER devices (with standard SPEAKER traits; drop fake artist channels)
   • One SCENE device per enabled preset (type SCENE, trait Scene, sceneReversible: false)
   │
   ▼
User speaks "Hey Google, activate Classic Rock" (or Routine -> ActivateScene)
   │
   ▼
Google Home EXECUTE (action.devices.commands.ActivateScene, deactivate=false)
   │
   ▼
Cloud Run smart_home.py validates preset_id + speaker_device_id ─► Existing Pub/Sub topic
   │
   ▼
Local PubSubWorker + PubSubMessageDeduper + Cast session/group safety check
   └─► MusicSelectionEngine resolves preset locally ─► SpeakerQueue.replace(...)
```

### Key Design & Safety Rules for Presets

1. **Bounded preset count and sanitized cloud mirror:** Cap synced presets (e.g., 25–30) so `SYNC` payloads remain fast and voice names do not collide. Store only opaque preset IDs, display names/nicknames, optional `roomHint`, and target speaker mapping in Cloud Storage; keep Plex playlists, mix rules, and artist names strictly local in `DATA_DIR`.
2. **Respect existing Cast ownership & group safety guards:** Reuse the `inspect_cast_session()` and `cast_group_state` patterns from [`voice_cold_start.py`](../src/plex_cast_bridge/voice_cold_start.py). By default, a preset activation should **not** clobber another Cast application or active Cast Group session; optionally allow a preset-level policy (e.g., *"only when idle or playing bridge-owned audio"*) rather than unconditional takeover.
3. **`sceneReversible: false` by default:** Setting `sceneReversible: false` prevents accidental *"turn off Classic Rock"* `deactivate: true` commands from stopping external Cast playback.
4. **Preset archetypes supported out of the box:**
   - **Plex Radio / Artist Radio** (e.g., *Plex Radio* using native Plex station if available or bridge similarity)
   - **Genre / Decade / Mood Mix** (e.g., *Classic Rock*, backed by `music_index.sqlite3` or saved bridge mix)
   - **Discover Music** (deep cuts / unplayed tracks + similarity expansion from `MusicSelectionEngine`)
   - **Favorites** (high-rated or recently favorited Plex tracks once verified per [playback-feature-roadmap.md](playback-feature-roadmap.md) #2)
   - **Saved Plex Playlist** (ordered track resolution via [playback-feature-roadmap.md](playback-feature-roadmap.md) #1)

---

## 6. Investigation 4 — Missing-Artist & Provider-Independent Music Discovery Architecture

### Provider-Independent `MusicSelectionEngine`

To decouple music selection from both Google Assistant and Gemini, the bridge should extract a single `MusicSelectionEngine` shared by the web dashboard, Voice Presets (`SCENE`), Voice Cold Start, and any optional standalone voice entry points.

```text
Input Request (free text, preset rule, or structured artist/album/track/playlist)
  │
  ▼
[1] Exact Authorized Plex Match (server_id + library_id + rating_key)
  │   • Exact artist / album / track / native Plex playlist / saved bridge mix
  │   • Ambiguity check: multiple matches -> return candidate list (never pick first blindly)
  ├── Found & unambiguous ──────────────────────────────────────────────► Playable Plex Queue
  │
  ▼ (Not found, or discovery/radio requested)
[2] In-Library Similarity & Tag Discovery (No Gemini required)
  │   • music_index.sqlite3 genres, moods, decades, play counts (deep cuts)
  │   • Plex artist genres / similar tags & optional verified native Plex station
  │
  ▼ (Need canonical normalization, aliases, or external similarity)
[3] Open External Metadata Discovery (No Gemini required)
  │   • MusicBrainz API (canonical name, MBID, aliases; 1 req/s limiter + SQLite TTL cache)
  │   • ListenBrainz Labs Similar Artists (by MBID) and/or Last.fm artist.getSimilar
  │   • Intersect external similar artists against authorized local Plex library
  │
  ▼ (Optional, opt-in only)
[4] Optional Gemini-Assisted Ranking / Discovery (Off by default)
  │   • Reuses mix_ai.py boundary (<=50 local candidates, redacted metadata, ID allowlist)
  │   • Never invents tracks or sends Plex URLs/tokens/audio
  │
  ▼ (Target artist/album still missing from Plex library)
[5] Explicit Missing-Artist Outcome (ZERO silent substitution, ZERO auto-download)
      • Return match_status="not_in_library" + canonical MBID/name
      • Surface labeled in-library similar artists (user must choose to play)
      • Offer explicit user actions:
          (a) Save to local Wanted Music list (SQLite in DATA_DIR)
          (b) Send to Lidarr ONLY on explicit user confirmation (non-searching default)
          (c) Open user-configured external streaming deep-link/handoff
```

### External Metadata APIs & Operational Constraints

| Source | Auth & Cost | Rate Limit / Policy | Role in `MusicSelectionEngine` |
| --- | --- | --- | --- |
| **MusicBrainz API** | Free, no API key required | Mandatory descriptive `User-Agent` (e.g., `PlexCastBridge/<ver> (<contact>)`); strict **1 req/sec per IP** (excess traffic triggers `503` / IP blocks). | Canonical artist/release normalization, alias matching (e.g., punctuation/spelling variants), MBID lookup for ListenBrainz & Lidarr. Backed by a persistent SQLite TTL cache. |
| **ListenBrainz Labs API** | Free, open-source (MetaBrainz) | Polite rate limiting; consumes MusicBrainz `artist_mbid` + active `algorithm` string. | Primary open-source similar-artist graph (session co-occurrence), requiring no commercial API key. |
| **Last.fm API (`artist.getSimilar`)** | Requires user-supplied `api_key` | Subject to Last.fm API Terms of Service & key quotas. | Optional secondary similarity & tag source when configured by the user. |
| **Gemini (`ai_router.py` / `mix_ai.py`)** | Optional `GEMINI_API_KEY` (off by default) | Token/quota cost; privacy-redacted candidate metadata only (`MAX_CANDIDATES = 50`). | Optional natural-language intent parsing and subjective mix ordering/explanation on top of locally retrieved candidates. |

### Capability Matrix: Without Gemini vs. With Optional Gemini

| Capability | Works Without Gemini? | With Optional Gemini Enabled |
| --- | --- | --- |
| Exact artist, album, track, playlist, and saved-mix resolution | **Yes** (deterministic normalization + Plex/SQLite lookup + ambiguity rejection) | Same deterministic fast-path (`_try_fast_artist_match` pattern), no AI needed |
| Genre, mood, decade, and deep-cut mixes | **Yes** (`music_index.sqlite3` SQL filtering in `mixes.py`) | Adds semantic ordering/curation over <=50 locally filtered candidates |
| Similar-artist discovery within Plex library | **Yes** (Plex tags + MusicBrainz aliases + ListenBrainz/Last.fm similarity intersected with Plex library) | Adds natural-language mood/vibe bridging and rationale for recommendations |
| Missing-artist detection, wanted list, Lidarr proposal, external handoff | **Yes** (100% deterministic) | Can translate loose natural-language discovery prompts into candidate artist names to check against Plex/MusicBrainz |

### Strict Safeguards: Wanted List, Lidarr, and External Streaming Fallback

1. **No silent substitution:** If the user asks for an artist not in their Plex library, the engine returns `match_status: "not_in_library"` alongside optional *labeled* in-library similar artists (`in_library_similar`), never silently queuing a different artist.
2. **Local Wanted-Music List (`DATA_DIR/music_index.sqlite3` or sibling SQLite):**
   - Stores `wanted_items(id, kind, name, artist_name, mbid, requested_at, source, status, notes)` where `status` is `'wanted'`, `'sent_to_lidarr'`, or `'acquired'`.
   - When a subsequent `music_index_scan.py` run indexes a matching artist/album, the bridge can automatically mark the local record `'acquired'`.
3. **Optional Authorized Lidarr Integration (Off by Default; Explicit Confirmation Required):**
   - Requires explicit operator opt-in (`LIDARR_URL`, `LIDARR_API_KEY` stored securely with secret redaction, never logged or exported).
   - Never triggered automatically by voice or failed searches; always requires explicit user confirmation (e.g., clicking *"Add to Lidarr"* in the dashboard or confirming a prompt).
   - Looks up canonical MBID (`GET /api/v1/artist/lookup`) and submits `POST /api/v1/artist` with safe non-acquiring defaults (`"monitored": false`, `"addOptions": {"monitor": "none", "searchForMissingAlbums": false}`) unless the user explicitly checks *"Monitor & search for missing albums"*.
4. **Explicit User-Configurable External Streaming Fallback (Off by Default):**
   - Users can configure preferred external fallback templates (e.g., Spotify, YouTube Music, Bandcamp, Apple Music search/artist URLs).
   - Because Google Nest speakers cannot be programmatically commanded by a local bridge to open Spotify/YouTube Music natively via Cast with arbitrary third-party credentials, the bridge surfaces an explicit clickable handoff link/card on the dashboard or phone shortcut rather than pretending the Nest will stream it automatically.

---

## 7. Investigation 5 — Nest Display Custom Web Receiver Architecture

### Architectural Assessment Using Home Assistant & Jellyfin References

Drawing on Home Assistant (`cast/media_player.py`, `plex/cast.py`) and Jellyfin Chromecast (`c2677827f830d905b5dee95315928086a3b264af`, studied strictly for architecture without copying GPL-2.0 code), a standalone Google Cast Application Framework (CAF) Web Receiver could support the following capabilities:

| Capability | Custom CAF Web Receiver Design | Feasibility & Constraints |
| --- | --- | --- |
| **Rich now-playing presentation, artwork & artist info** | Custom HTML/CSS/JS receiver using `PlayerDataBinder`, `MusicTrackMediaMetadata`, and bridge-proxied artwork/bio/similar-artist JSON. | **Feasible on Nest Hub**; requires HTTPS-accessible assets and safe tokenless artwork/metadata proxy URLs so Plex tokens are not exposed in Cast status broadcasts. |
| **Playback controls (touch & sender)** | `cast.framework.ui.Controls.getInstance()` (`assignButton`, `ControlsSlot`) synchronized with `PlayerManager.setSupportedMediaCommands(...)`. | **Feasible on Nest Hub** touch screen; audio-only speakers ignore visual UI controls. |
| **Favorites (`Like` / `Dislike`)** | Declare `Command.LIKE` / `Command.DISLIKE` and intercept `cast.framework.messages.MessageType.USER_ACTION` (`UserActionRequestData`), forwarding to bridge → Plex rating update and updating `MediaInformation.userActionStates`. | **Feasible**, provided the receiver has an authenticated, scoped callback channel back to the bridge. |
| **Queue management** | CAF `QueueManager` backed by bridge `SpeakerQueue` as durable source of truth (avoiding Jellyfin's volatile JS-only `PlaybackManager` memory). | **Feasible**, but Google's receiver lifecycle terminates on last-sender disconnect or idle timeout (`disableIdleTimeout` is documented only for non-media apps), so bridge-side checkpointing remains essential. |
| **Music recommendations on display** | Populate `cast.framework.ui.BrowseContent` and `BrowseItem` carousels on Nest Hub with bridge `MusicSelectionEngine` recommendations (similar artists, mixes, presets) for touch-to-play. | **Feasible on Nest Hub**; genuine UX advantage over DMR, though still touch/sender-driven rather than idle voice-driven. |
| **Standard Assistant media commands** | Native CAF `PlayerManager` voice transport support (`PLAY`, `PAUSE`, `STOP`, `NEXT`, `PREVIOUS`, `SEEK`, `REPEAT`, `SHUFFLE`, `PLAY_AGAIN`, `PLAYBACK_RATE`, `USER_ACTION`), gated by `CastReceiverOptions.enforceSupportedCommands`. | **Supported while active**; does not enable idle startup or arbitrary artist search. |
| **Audio-only Nest compatibility** | Must enable *"Supports Google Cast for Audio"* in Cast Developer Console, detect `DeviceCapabilities.DISPLAY_SUPPORTED`, use lightweight audio-only rendering, and map hardware volume appropriately. | **Feasible**, requires explicit console toggle and low-memory discipline. |
| **Cast Group compatibility** | Cast platform handles static groups and dynamic Stream Expansion (Output Switcher) when audio-only support is enabled. | **Feasible in spec**, requires physical hardware validation across static, dynamic, and overlapping Cast Groups. |

### Three-Way Receiver Comparison

| Dimension | 1. Default Media Receiver (`CC1AD845`) *(Current)* | 2. Native Plex Receiver (`9AC194DC`) *(Experimental candidate)* | 3. Standalone Custom CAF Web Receiver |
| --- | --- | --- | --- |
| **Rich display UI & touch recommendations** | Basic Google generic audio UI; no custom bio or `BrowseContent` carousels | Plex-branded UI; exact Nest Hub touch/metadata behavior untested | Full custom now-playing UI, artist info, `LIKE`/`DISLIKE` (`USER_ACTION`), `BrowseContent` recommendations |
| **Queue ownership** | Bridge `SpeakerQueue` + 1-track Cast prequeue | Plex server `PlayQueue` via `PlexController` | Bridge `SpeakerQueue` + CAF `QueueManager` |
| **Codec / transcode probing** | None on receiver; relies on Cast device defaults | Negotiated by Plex receiver + PMS | Receiver can call CAF `canDisplayType()` (as in Jellyfin's `codecSupportHelper.ts`) to request tailored PMS transcoding |
| **Plex history / session accuracy** | Unverified hypothesis; plays raw Plex part URLs | Likely native Plex semantics (hardware verification still required) | Must explicitly implement Plex timeline/session start-progress-stop reporting |
| **Idle Nest arbitrary voice routing** | **No** | **No** | **No** |
| **Operational & security burden** | **Lowest** (already working) | **Low–Medium** (existing PyChromecast dependency; compatibility unverified) | **Highest** ($5 Cast Console fee, public HTTPS hosting, dev-device serial registration or publication review, LAN HTTPS/scoped-auth bridge proxy, CAF SDK maintenance) |

### Comparative Verdict: Custom Receiver vs. Native Plex Receiver for Voice

**A custom Web Receiver offers zero advantage over the Default Media Receiver (`CC1AD845`) or the native Plex receiver (`9AC194DC`) for receiving spoken media requests from an idle Nest speaker or display.** A Cast receiver ID is a playback runtime target, not a Google Assistant music-provider integration. The only justified reasons to build a custom Web Receiver later would be Nest Hub visual/touch UX (`BrowseContent` discovery, custom artwork/artist info, `USER_ACTION` favorites), receiver-side `canDisplayType()` codec negotiation, and bridge-controlled Plex session/timeline reporting—and even those should be evaluated **only after** the tabled native Plex receiver hardware matrix in [native_plex_receiver_report.md](../scripts/experiments/native_plex_receiver_report.md) is completed.

---

## 8. Investigation 6 — Alternative Standalone Voice Entry Points (No Home Assistant)

> [!NOTE]
> **Separate Track:** The options below do **not** use the Nest's built-in microphone. They are assessed solely as practical workarounds because Google blocks arbitrary spoken artist and music-discovery routing from idle Nest speakers to self-hosted services, and none require Home Assistant.

All three entry points converge on a single authenticated bridge endpoint (e.g., `POST /api/selection/voice-command` backed by `MusicSelectionEngine`) that resolves the spoken request and casts to any discovered Nest speaker or Cast Group:

| Entry Point | How It Works (No Home Assistant) | Pros | Limitations & Security Requirements |
| --- | --- | --- | --- |
| **1. Phone / Watch OS Shortcuts (iOS Shortcuts, Android Shortcuts / Tasker)** | User triggers Siri/Action button/watch or home-screen shortcut → OS dictates text locally → Shortcut sends authenticated HTTPS/VPN request (`{"text": "play music similar to Radiohead", "speaker": "Master Bedroom"}`) to bridge → bridge casts to Nest. | Zero extra hardware, high dictation accuracy, works anywhere over Tailscale/WireGuard, lowest engineering effort. | Requires speaking to phone/watch rather than across-the-room Nest mic; must require local/VPN API key auth. |
| **2. Dashboard PWA Microphone (Browser)** | Web dashboard mic button captures speech in browser. **Option A:** `MediaRecorder` / Web Audio `AudioWorklet` streams PCM to a local `whisper.cpp` or `faster-whisper` sidecar (100% private). **Option B:** Browser `SpeechRecognition` (Web Speech API) sends audio to browser vendor's cloud. | Built directly into existing bridge web UI; works on wall tablets, phones, and laptops. | Browsers strictly require **HTTPS** (or `localhost`) for `getUserMedia` microphone access; Option B depends on vendor cloud and inconsistent browser support, so local Whisper is preferred for privacy. |
| **3. Standalone Local Voice Satellite** | Dedicated mic hardware (e.g., Raspberry Pi + USB/ReSpeaker mic or ESP32-S3 audio node) runs local wake-word detection (`openWakeWord`) + local STT (`whisper.cpp` for lightweight CPU/edge, or `faster-whisper` on a local GPU/server) in a tiny standalone daemon posting directly to the bridge API. | True hands-free room voice with arbitrary spoken artist, album, mood, and discovery queries, 100% local, zero Google Cloud or Home Assistant dependency. | Requires dedicated microphone hardware per room and wake-word tuning/echo cancellation (cannot reuse Nest's internal far-field mic array). |

---

## 9. Smallest Independent Proof-of-Concept Tests & Required Approvals

### Minimal Isolated Proof-of-Concept Tests

| POC | Scope & Verification Target | What It Proves | What It Does **NOT** Prove |
| --- | --- | --- | --- |
| **POC 1: `SCENE` Presets + Routine** | Add unit tests for `SCENE` `SYNC` generation, `ActivateScene` parsing, and sanitized catalog sync; manually test 2 presets + 1 Google Home Routine on an isolated `[test]` Google Home integration and test speaker. | End-to-end zero-new-GCP-resource preset playback from Nest mic using legitimate Google Home traits. | Arbitrary unspoken/unconfigured artist discovery from idle Nest mic. |
| **POC 2: `MusicSelectionEngine` + Metadata + Wanted/Lidarr Dry-Run** | Offline CLI/pytest harness exercising exact match + ambiguity rejection, MusicBrainz (1 req/s + cache) + ListenBrainz/Last.fm similarity, SQLite `wanted_items`, and mocked Lidarr `POST /api/v1/artist` (`monitored: false`, `searchForMissingAlbums: false`). | Complete provider-independent discovery and safe missing-artist workflow without Gemini or hardware playback. | Real Nest voice routing or Cast audio format compatibility. |
| **POC 3: Tabled Native Plex Receiver (`9AC194DC`) Hardware Check** | Resume the already-scoped single-track & queue tests in [native_plex_receiver_report.md](../scripts/experiments/native_plex_receiver_report.md) during an approved maintenance window with reduced volume and isolated data directory. | Whether `9AC194DC` improves queue continuity, Plex sessions/history, artwork, and group playback on Nest Hub vs. DMR. | Voice routing or custom display `BrowseContent` UX. |
| **POC 4: Standalone Shortcut Endpoint** | Single authenticated `POST /api/selection/voice-command` dry-run + iOS/Android Shortcut returning resolved `match_status`, candidate tracks, or `not_in_library` + similar-artist options. | Arbitrary spoken discovery from phone/watch to any Nest speaker without Home Assistant. | Hands-free Nest built-in microphone dispatch. |
| **POC 5 *(Conditional)*: Minimal CAF Receiver + CaC Tool** | Only if POC 3 leaves unresolved display/codec gaps: minimal dev-registered CAF HTML receiver tested via `casttool.appspot.com/cactool/` (`LOAD` / `LOAD_BY_ENTITY`) and Nest Hub `BrowseContent`. | Receiver-side `entity` parsing, `BrowseContent`, `USER_ACTION`, and `canDisplayType()` behavior. | Real Google Assistant voice dispatch (CaC Tool is strictly simulated). |

### Required Hardware, Developer Accounts, and Approvals

| Requirement | Purpose | Cost / Gate / Constraint |
| --- | --- | --- |
| **Google Home Developer Console (`[test]` integration)** | `SCENE` preset sync & Routine testing | Free console access; existing GCP project (`Cloud Run` + `Pub/Sub` + `Firestore` + `GCS`). Public distribution requires Works with Google Home certification (note: `SCENE`-only integrations are ineligible without `SPEAKER` devices). |
| **Google Cast SDK Developer Console** *(only if custom receiver is pursued)* | Custom Web Receiver App ID, dev-device serial whitelisting, *"Supports Google Cast for Audio"* flag | **$5 non-refundable** registration fee; unpublished apps require registering each test Cast device's serial number; public release requires Google review and permanent public HTTPS hosting. |
| **Google Assistant Media Actions Partner Program** | Native *"play [artist] on [service]"* from idle Nest mic | **Blocked / N/A** for open-source self-hosted personal libraries; requires closed BD partnership and centralized feeds. |
| **Metadata / External API Keys** | MusicBrainz / ListenBrainz / Last.fm / Lidarr / Gemini | MusicBrainz & ListenBrainz require no key (mandatory MusicBrainz `User-Agent` + 1 req/s throttle). Last.fm requires user API key. Lidarr & Gemini are optional and disabled by default. |
| **Test Hardware & Operator Approvals** | Physical validation of presets, Cast Groups, audio-only speakers, and receivers | Requires 1 Nest Hub display, 1 audio-only Nest speaker, and a 2-speaker Cast Group; must use an isolated candidate data directory/subscription or an explicitly approved maintenance window per [voice-cold-start-acceptance.md](voice-cold-start-acceptance.md). |

---

## 10. Prioritized Recommendation for Further Development

1. **P1 — Configurable Voice Presets via `SCENE` + Google Home Routines (Zero new GCP resources):**
   - Replace the unreliable fake `availableChannels` / `availableApplications` artist injection in [`smart_home.py`](../gcp-cloud-run/src/cloud_gateway/smart_home.py) with bounded, user-configured `action.devices.types.SCENE` presets (e.g., *Plex Radio*, *Classic Rock*, *Discover Music*, *Favorites*, *Saved Plex Playlist*), preserving existing Cast idle/ownership/group safety guards and documenting Google Home Routine / Script Editor setup.
2. **P2 — Provider-Independent Music Selection & Discovery Layer (Works without Gemini):**
   - Implement `MusicSelectionEngine` with exact disambiguated Plex matching, `music_index.sqlite3` tag/deep-cut discovery, MusicBrainz + ListenBrainz (and optional Last.fm) similarity, optional opt-in Gemini curation (`mix_ai.py` pattern), a local SQLite wanted-music list, and strictly opt-in/explicitly confirmed Lidarr (`monitored: false` default) and external streaming handoff.
3. **P3 — Optional Standalone Voice Entry Point (No Home Assistant):**
   - Expose an authenticated local/VPN selection endpoint and document an iOS/Android Shortcut (plus optional HTTPS dashboard microphone with local `whisper.cpp`/`faster-whisper` or standalone `openWakeWord` satellite) wired into P2 so users who want arbitrary spoken artist and discovery requests can use them immediately without Home Assistant.
4. **P4 — Complete Tabled Native Plex Receiver (`9AC194DC`) Hardware Validation:**
   - Run the deferred single-track, queue, session/history, and group hardware matrix in [native_plex_receiver_report.md](../scripts/experiments/native_plex_receiver_report.md) before committing to any receiver engine change.
5. **P5 — Conditional Custom Web Receiver (UX/Codec Only, Never for Voice Routing):**
   - Revisit a custom CAF Web Receiver **only** if P4 reveals concrete Nest Hub display, touch-discovery (`BrowseContent`), favorites (`USER_ACTION`), or codec-transcoding (`canDisplayType()`) gaps that justify the $5 registration, public HTTPS hosting, LAN auth proxy, and ongoing CAF SDK maintenance burden.

### Explicit Non-Goals

- **Do not** pursue Google Media Actions music-provider onboarding for self-hosted personal Plex libraries, and never submit private libraries or credentials to external indexing feeds.
- **Do not** rely on deprecated Conversational Actions or unsupported Nest microphone transcript interception.
- **Do not** spoof artists as fake TV channels or applications to bypass Smart Home trait semantics.
- **Do not** introduce a Home Assistant dependency, copy GPL-2.0 Jellyfin code, silently substitute unrelated music for missing artists, or automatically acquire/download media without explicit user authorization.
