# Voice Scenes

Voice Scenes are named Google Home **Scene** devices that start a **preconfigured Plex selection** on a chosen Cast speaker. They use the same Cloud Run → Pub/Sub → bridge path as other Google Home controls. You manage them in the dashboard **Scenes** page without editing YAML or the Script Editor for basic setup.

## Enable scenes

1. Link Plex and Google Home (see Settings).
2. Expose at least one speaker to Google Home.
3. Open **Scenes**, choose a **default speaker**, enable **built-in Voice Scenes**, and turn on the templates you want.
4. Use **Preview selection** (dry-run) before disabling dry-run on a scene.
5. Wait for **Pending sync** to clear; the bridge uploads the catalog and requests HomeGraph sync automatically.

Built-in templates are **off by default** on new and upgraded installs until you enable them explicitly.

## Speaking to Google

| Phrase | Status |
| --- | --- |
| **Hey Google, activate Amber Mode.** | Verified on physical Nest hardware (direct Scene, no Routine). |
| **Hey Google, activate the Plex Discovery scene.** | Recommended explicit music Scene wording; verify on your hardware before relying on it. |
| **Hey Google, play plex radio** (via optional Routine) | Verified when mapped to `ActivateScene` in Script Editor; not required if direct activation works. |

Google matches **user-approved scene names and nicknames** synced from the bridge. Those names are visible to Google; selection rules and library contents stay local.

Optional Google Home Routines can map personalized phrases (for example “play Plex Radio”). They are not required when direct Scene activation works.

**Not supported:** arbitrary spoken artist or discovery searches (for example “play an artist on Plex”). Use Scenes or the dashboard instead.

## Playback safety

- Default policy **idle only**: scenes run only when the destination is confirmed idle. Active or paused **non-Plex** Cast apps and **Cast Groups** are never interrupted.
- **Allow replacing bridge Plex playback** (`idle_or_plex_owned`) is opt-in per scene. Repeating the same scene does not restart playback when the bridge already owns the session.
- **Dry-run** prevents Cast playback while you verify routing and track resolution.

## Limits

- Up to **25** Google-visible scenes by default.
- **Smart DJ** requires a configured Gemini API key.
- Some templates need the optional **music library index** (Discovery, Classics, Deep Cuts, Chill).

See [Voice Scenes acceptance](voice-scenes-acceptance.md) for migration from the experimental image and remaining hardware gates.
