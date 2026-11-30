import json
import logging
import math
import re
from pathlib import Path
from typing import Any

from .config import Settings
from .pubsub_service import PubSubService

log = logging.getLogger(__name__)

DEVICE_ID = "plex-jukebox"
SCENE_ID_PREFIX = "plex-scene:"
DEFAULT_MAX_SYNCED_SCENES = 25


class UnsupportedCommandError(ValueError):
    """Raised when Google sends a Smart Home command this bridge does not handle."""

    def __init__(self, command: str):
        self.command = command
        super().__init__(f"Unsupported Smart Home command: {command}")


class InvalidCommandParameters(ValueError):
    """Raised when a recognized Smart Home command has invalid parameters."""

    def __init__(self, command: str, error_code: str = "hardError"):
        self.command = command
        self.error_code = error_code
        super().__init__(f"Invalid parameters for Smart Home command: {command}")


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", text.strip().lower())
    return cleaned.strip("_")


def generate_voice_synonyms(name: str) -> list[str]:
    """Generate normalized phonetic/voice-friendly synonyms for speech recognition."""
    raw = name.strip()
    if not raw:
        return []

    synonyms: list[str] = [raw]

    def _add(val: str):
        v = re.sub(r"\s+", " ", val.strip())
        if v and v.casefold() not in {s.casefold() for s in synonyms}:
            synonyms.append(v)

    # Replace & with 'and'
    if "&" in raw:
        _add(raw.replace("&", " and "))
    if "+" in raw:
        _add(raw.replace("+", " and "))

    # Replace hyphens/slashes with spaces (e.g., "Wu-Tang Clan" -> "Wu Tang Clan")
    if any(ch in raw for ch in ("-", "/", "_", ".")):
        _add(re.sub(r"[-/_.]+", " ", raw))
        _add(re.sub(r"[-/_.]+", "", raw))

    # Strip all non-alphanumeric punctuation
    alnum = re.sub(r"[^a-zA-Z0-9\s]", " ", raw)
    _add(alnum)

    # Leading article stripping ("The Chemical Brothers" -> "Chemical Brothers", "A Tribe Called Quest" -> "Tribe Called Quest")
    for prefix in ("The ", "the ", "A ", "a "):
        if raw.startswith(prefix) and len(raw) > len(prefix) + 2:
            _add(raw[len(prefix):])

    # DJ variations ("DJ Shadow" -> "D J Shadow", "Deejay Shadow")
    if raw.upper().startswith("DJ "):
        rest = raw[3:].strip()
        _add(f"D J {rest}")
        _add(f"Deejay {rest}")

    # Radio suffix
    _add(f"{raw} Radio")

    return synonyms


def load_catalog(catalog_path: Path) -> dict[str, Any]:
    if catalog_path.exists():
        try:
            with open(catalog_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as exc:
            log.warning(f"Failed to read catalog from {catalog_path}: {exc}")

    # Fallback default catalog
    return {
        "genres": ["Rock", "Jazz", "Electronic", "Classical", "Pop", "Hip Hop"],
        "artists": ["Nirvana", "Pink Floyd", "Radiohead", "The Beatles", "Miles Davis"],
        "themes": ["Upbeat 90s rock", "Relaxing acoustic", "Late night jazz"],
        "inputs": ["Master Bedroom", "Living Room", "Office", "test speaker"],
        "speakers": [
            {
                "id": f"{DEVICE_ID}:Master Bedroom",
                "name": "Plex",
                "nicknames": ["Plex", "Plex Cast Bridge"],
                "roomHint": "Master Bedroom",
                "speaker_name": "Master Bedroom",
                "enabled": True,
            }
        ],
    }


def _build_shared_attributes(catalog_data: dict[str, Any]) -> dict[str, Any]:
    """Attributes shared by each virtual Plex speaker device (SPEAKER type)."""
    genres = catalog_data.get("genres", [])
    artists = catalog_data.get("artists", [])
    themes = catalog_data.get("themes", [])

    available_channels = []
    ch_num = 1
    for artist in artists:
        key = f"artist_{slugify(artist)}"
        available_channels.append({
            "key": key,
            "names": generate_voice_synonyms(artist),
            "number": str(ch_num),
        })
        ch_num += 1

    for theme in themes:
        key = f"theme_{slugify(theme)}"
        available_channels.append({
            "key": key,
            "names": generate_voice_synonyms(theme) + [f"{theme} Mix"],
            "number": str(ch_num),
        })
        ch_num += 1

    available_applications = []
    for genre in genres:
        key = f"app_genre_{slugify(genre)}"
        syns = generate_voice_synonyms(genre) + [f"{genre} Music"]
        available_applications.append({
            "key": key,
            "names": [{"name_synonym": syns, "lang": "en"}],
        })

    for theme in themes:
        key = f"app_theme_{slugify(theme)}"
        available_applications.append({
            "key": key,
            "names": [{"name_synonym": generate_voice_synonyms(theme), "lang": "en"}],
        })

    return {
        "availableApplications": available_applications,
        "availableChannels": available_channels,
        # MediaState: do not claim Report State; QUERY returns conservative defaults.
        "supportActivityState": False,
        "supportPlaybackState": False,
        "transportControlSupportedCommands": [
            "NEXT",
            "PREVIOUS",
            "PAUSE",
            "RESUME",
            "STOP",
        ],
        "volumeMaxLevel": 100,
        "volumeCanMuteAndUnmute": True,
        "levelStepSize": 5,
        "commandOnlyOnOff": True,
        "queryOnlyOnOff": False,
        "commandOnlyVolume": True,
        "commandOnlyChannel": True,
        "commandOnlyAppSelector": True,
    }


def _speaker_is_exposed(spk: dict[str, Any]) -> bool:
    """Whether this destination should appear in Google Home SYNC.

    Playback enablement is separate: visible-but-disabled devices sync, then
    EXECUTE rejects with deviceTurnedOff.
    """
    if spk.get("removed"):
        return False
    # Legacy catalogs without google_home_visible: treat enabled speakers as exposed.
    if "google_home_visible" not in spk:
        return bool(spk.get("enabled", True))
    return bool(spk.get("google_home_visible"))


def _playback_target(spk: dict[str, Any]) -> str | None:
    return (
        (spk.get("speaker_name") or spk.get("room_hint") or spk.get("roomHint") or "").strip()
        or None
    )


def _device_id(spk: dict[str, Any]) -> str:
    return (spk.get("google_home_device_id") or spk.get("id") or "").strip()


def find_speaker_record(catalog_data: dict[str, Any], device_id: str | None) -> dict[str, Any] | None:
    if not device_id:
        return None
    for spk in catalog_data.get("speakers") or []:
        if _device_id(spk) == device_id:
            return spk
    return None


def resolve_execute_speaker(
    catalog_data: dict[str, Any],
    device_id: str | None,
    default_speaker: str | None = None,
) -> tuple[str | None, str | None]:
    """Map a Google Home device id to a Cast playback target.

    Returns (speaker_name, error_code). error_code is set when the device must be rejected.
    """
    _ = default_speaker
    if not device_id:
        return None, "deviceNotFound"
    spk = find_speaker_record(catalog_data, device_id)
    if spk is None:
        return None, "deviceNotFound"
    if spk.get("removed") or not _speaker_is_exposed(spk):
        return None, "deviceNotFound"
    if not spk.get("enabled", True):
        return None, "deviceTurnedOff"
    target = _playback_target(spk)
    if not target:
        return None, "deviceNotFound"
    return target, None


def build_sync_devices(catalog_data: dict[str, Any], default_speaker: str = "Master Bedroom") -> list[dict[str, Any]]:
    """One virtual Plex SPEAKER device per Google-Home-visible Cast destination."""
    _ = default_speaker
    shared_attributes = _build_shared_attributes(catalog_data)
    raw_speakers = catalog_data.get("speakers") or []
    devices: list[dict[str, Any]] = []

    for spk in raw_speakers:
        if not _speaker_is_exposed(spk):
            continue
        dev_id = _device_id(spk)
        if not dev_id:
            continue
        display = (spk.get("google_home_name") or spk.get("name") or "Plex").strip() or "Plex"
        nicknames = spk.get("nicknames") if isinstance(spk.get("nicknames"), list) else [display]
        # Avoid identical generic nicknames across devices (ambiguous voice targeting).
        nicknames = [n for n in nicknames if isinstance(n, str) and n.strip()]
        if display not in nicknames:
            nicknames = [display, *nicknames]
        room_hint = (spk.get("room_hint") or spk.get("roomHint") or "").strip() or None

        device: dict[str, Any] = {
            "id": dev_id,
            "type": "action.devices.types.SPEAKER",
            "traits": [
                "action.devices.traits.MediaState",
                "action.devices.traits.OnOff",
                "action.devices.traits.Volume",
                "action.devices.traits.TransportControl",
                "action.devices.traits.AppSelector",
                "action.devices.traits.Channel",
            ],
            "name": {
                "name": display,
                "nicknames": nicknames,
                "defaultNames": [display],
            },
            "willReportState": False,
            "deviceInfo": {
                "manufacturer": "Plex Cast Bridge",
                "model": spk.get("model") or "Plex Cast Bridge",
                "hwVersion": "1.0",
                "swVersion": "2.0",
            },
            "attributes": shared_attributes,
        }
        # Optional hint only — Google Home app room assignments remain authoritative.
        if room_hint:
            device["roomHint"] = room_hint
        devices.append(device)

    return devices


def build_sync_device(catalog_data: dict[str, Any]) -> dict[str, Any]:
    """Backwards-compatible helper returning the primary virtual device."""
    devices = build_sync_devices(catalog_data)
    if not devices:
        raise ValueError("No enabled speakers in catalog")
    return devices[0]


def extract_speaker_from_device_id(device_id: str | None, default_speaker: str | None) -> str | None:
    """Deprecated: prefer resolve_execute_speaker with catalog lookup."""
    if device_id and device_id.startswith(f"{DEVICE_ID}:") and ":" in device_id:
        _, rest = device_id.split(":", 1)
        if rest and not rest.startswith(("cast-", "id-")):
            return rest.strip()
    return default_speaker


def resolve_input_key(raw_input: str | None, catalog_inputs: list[str]) -> str | None:
    if not raw_input:
        return None
    val = raw_input.strip()
    if val.startswith("input_"):
        slug = val[len("input_"):]
        for inp in catalog_inputs:
            if slugify(inp) == slug:
                return inp
        return slug.replace("_", " ").title()
    return val


def resolve_app_key(raw_app: str | None) -> str:
    if not raw_app:
        return "music"
    val = raw_app.strip()
    if val.startswith("app_genre_"):
        return val[len("app_genre_"):].replace("_", " ").title()
    if val.startswith("app_theme_"):
        return val[len("app_theme_"):].replace("_", " ").title()
    return val


def parse_execute_command(
    command: str,
    params: dict[str, Any],
    target_speaker: str | None,
    catalog_inputs: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    cmd_lower = command.lower().strip()
    inputs_list = catalog_inputs or []

    if cmd_lower == "action.devices.commands.selectchannel":
        channel_name = params.get("channelName") or params.get("channelCode") or params.get("channelNumber")
        query = str(channel_name) if channel_name else "radio"
        if query.startswith("artist_"):
            query = query[len("artist_"):].replace("_", " ").title()
        elif query.startswith("theme_"):
            query = query[len("theme_"):].replace("_", " ").title()
        payload = {"action": "play", "query": query}

    elif cmd_lower == "action.devices.commands.appsearch":
        query = params.get("query") or params.get("category") or params.get("application") or "music"
        payload = {"action": "play", "query": str(query)}

    elif cmd_lower == "action.devices.commands.appselect":
        raw_app = params.get("newApplicationName") or params.get("newApplication") or "music"
        query = resolve_app_key(str(raw_app))
        payload = {"action": "play", "query": query}

    elif cmd_lower in ("action.devices.commands.setinput",):
        raw_input = params.get("newInput")
        speaker = resolve_input_key(raw_input, inputs_list) or target_speaker
        payload = {"action": "resume", "speaker": speaker}

    elif cmd_lower == "action.devices.commands.medianext":
        payload = {"action": "next"}

    elif cmd_lower in ("action.devices.commands.mediaprevious", "action.devices.commands.mediaprev"):
        payload = {"action": "previous"}

    elif cmd_lower == "action.devices.commands.mediapause":
        payload = {"action": "pause"}

    elif cmd_lower == "action.devices.commands.mediaresume":
        payload = {"action": "resume"}

    elif cmd_lower == "action.devices.commands.mediastop":
        payload = {"action": "stop"}

    elif cmd_lower == "action.devices.commands.onoff":
        is_on = params.get("on", True)
        payload = {"action": "resume" if is_on else "pause"}

    elif cmd_lower == "action.devices.commands.setvolume":
        vol = params.get("volumeLevel")
        if isinstance(vol, bool) or not isinstance(vol, int):
            raise InvalidCommandParameters(command)
        if not 0 <= vol <= 100:
            raise InvalidCommandParameters(command, "valueOutOfRange")
        vol_float = round(vol / 100.0, 2)
        payload = {"action": "volume", "volume": vol_float}

    elif cmd_lower == "action.devices.commands.volumerelative":
        if "relativeSteps" in params:
            rel = params.get("relativeSteps")
            if isinstance(rel, bool) or not isinstance(rel, int):
                raise InvalidCommandParameters(command)
            rel_float = max(-100, min(100, rel * 5)) / 100.0
        elif "volumeRelativeLevel" in params:
            # Accept the previous bridge parameter during transition, but use
            # Google's documented relativeSteps parameter for new requests.
            rel = params.get("volumeRelativeLevel")
            if (isinstance(rel, bool) or not isinstance(rel, (int, float))
                    or isinstance(rel, float) and not math.isfinite(rel)):
                raise InvalidCommandParameters(command)
            rel_float = max(-100, min(100, rel)) / 100.0
        else:
            raise InvalidCommandParameters(command)
        rel_float = round(max(-1.0, min(1.0, rel_float)), 2)
        payload = {"action": "volume", "relative_volume": rel_float}

    elif cmd_lower == "action.devices.commands.mute":
        muted = params.get("mute")
        if not isinstance(muted, bool):
            raise InvalidCommandParameters(command)
        payload = {"action": "mute", "mute": muted}

    else:
        log.warning(f"Unrecognized Google Smart Home command: {command}")
        raise UnsupportedCommandError(command)

    if "speaker" not in payload and target_speaker:
        payload["speaker"] = target_speaker

    return payload


def _resolve_catalog(settings: Settings, catalog_store: Any | None) -> dict[str, Any]:
    fallback = load_catalog(settings.get_catalog_file())
    if catalog_store is None or not getattr(settings, "use_cloud_catalog", True):
        return fallback
    try:
        cloud = catalog_store.load_catalog(fallback=fallback)
        return cloud or fallback
    except Exception as exc:
        log.warning("Cloud catalog load failed; using local fallback: %s", exc)
        return fallback


def _scene_records_index(
    catalog_data: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    raw = catalog_data.get("voice_scenes") or []
    by_id: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    if not isinstance(raw, list):
        return by_id, duplicates
    for item in raw:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        if not sid:
            continue
        if sid in by_id:
            duplicates.add(sid)
        else:
            by_id[sid] = item
    return by_id, duplicates


def _resolve_scene_destination(
    catalog_data: dict[str, Any],
    scene: dict[str, Any],
    default_speaker: str,
) -> tuple[str | None, str | None]:
    dest_id = str(scene.get("destination_device_id") or "").strip()
    if not dest_id:
        return None, "deviceNotFound"
    target, route_error = resolve_execute_speaker(catalog_data, dest_id, default_speaker)
    if route_error:
        return None, route_error
    if not target:
        return None, "deviceNotFound"
    return target, None


def build_scene_sync_devices(
    catalog_data: dict[str, Any],
    *,
    max_synced_scenes: int = DEFAULT_MAX_SYNCED_SCENES,
) -> list[dict[str, Any]]:
    """Build Google Home SYNC payloads for valid, sanitized, exposed SCENE devices."""
    by_id, duplicates = _scene_records_index(catalog_data)
    devices: list[dict[str, Any]] = []
    for sid, scene in by_id.items():
        if len(devices) >= max_synced_scenes:
            break
        if sid in duplicates or not sid.startswith(SCENE_ID_PREFIX):
            continue
        if scene.get("deleted") or not scene.get("google_home_visible", False):
            continue
        name = " ".join(str(scene.get("name") or "").split())
        if not name:
            continue
        dest_id = str(scene.get("destination_device_id") or "").strip()
        spk = find_speaker_record(catalog_data, dest_id)
        if spk is None or spk.get("removed") or not _speaker_is_exposed(spk):
            continue

        raw_nicks = scene.get("nicknames") if isinstance(scene.get("nicknames"), list) else [name]
        nicknames = [n.strip() for n in raw_nicks if isinstance(n, str) and n.strip()]
        if name not in nicknames:
            nicknames = [name, *nicknames]

        device: dict[str, Any] = {
            "id": sid,
            "type": "action.devices.types.SCENE",
            "traits": ["action.devices.traits.Scene"],
            "name": {
                "name": name,
                "nicknames": nicknames,
                "defaultNames": [name],
            },
            "willReportState": False,
            "attributes": {
                "sceneReversible": False,
            },
            "deviceInfo": {
                "manufacturer": "Plex Cast Bridge",
                "model": "Plex Cast Bridge Voice Scene",
                "hwVersion": "1.0",
                "swVersion": "2.0",
            },
        }
        room_hint = (scene.get("room_hint") or spk.get("room_hint") or spk.get("roomHint") or "").strip()
        if room_hint:
            device["roomHint"] = room_hint
        devices.append(device)
    return devices


def _query_scene_state(
    catalog_data: dict[str, Any],
    scene_id: str,
    by_id: dict[str, dict[str, Any]],
    duplicates: set[str],
) -> dict[str, Any]:
    if scene_id in duplicates:
        return {"status": "ERROR", "errorCode": "deviceNotFound"}
    scene = by_id.get(scene_id)
    if scene is None or scene.get("deleted") or not scene.get("google_home_visible", False):
        return {"status": "ERROR", "errorCode": "deviceNotFound"}
    dest_id = str(scene.get("destination_device_id") or "").strip()
    spk = find_speaker_record(catalog_data, dest_id)
    if spk is None or spk.get("removed") or not _speaker_is_exposed(spk):
        return {"status": "ERROR", "errorCode": "deviceNotFound"}
    speaker_online = (spk.get("availability") or "online") != "offline"
    online = bool(scene.get("enabled", True) and spk.get("enabled", True) and speaker_online)
    return {"online": online, "status": "SUCCESS"}


def _validate_scene_executions(executions: Any) -> str | None:
    if not isinstance(executions, list) or not executions:
        return "hardError"
    for exec_item in executions:
        if not isinstance(exec_item, dict):
            return "hardError"
        cmd_name = exec_item.get("command")
        params = exec_item.get("params", {})
        if not isinstance(cmd_name, str) or not isinstance(params, dict):
            return "hardError"
        if cmd_name.lower().strip() != "action.devices.commands.activatescene":
            return "notSupported"
        deactivate = params.get("deactivate")
        if type(deactivate) is not bool:
            return "hardError"
        if deactivate is True:
            return "functionNotSupported"
    return None


def _build_speaker_query_states(catalog_data: dict[str, Any], requested_ids: list[str]) -> dict[str, Any]:
    device_states: dict[str, Any] = {}
    for dev_id in requested_ids:
        spk = find_speaker_record(catalog_data, dev_id)
        if spk is None or not _speaker_is_exposed(spk):
            device_states[dev_id] = {"status": "ERROR", "errorCode": "deviceNotFound"}
            continue
        online = (spk.get("availability") or "online") != "offline"
        # MediaState supportPlaybackState is false — do not invent playbackState.
        device_states[dev_id] = {"online": online, "status": "SUCCESS"}
    return device_states


async def _execute_scene_devices(
    scene_ids: list[str],
    executions: Any,
    catalog_data: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    duplicates: set[str],
    default_speaker: str,
    pubsub_service: PubSubService,
) -> tuple[list[str], list[dict[str, Any]]]:
    success_ids: list[str] = []
    errors: list[dict[str, Any]] = []
    for sid in scene_ids:
        if sid in duplicates:
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
            continue
        scene = by_id.get(sid)
        if scene is None or scene.get("deleted") or not scene.get("google_home_visible", False):
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
            continue
        target_speaker, route_error = _resolve_scene_destination(catalog_data, scene, default_speaker)
        if route_error == "deviceNotFound":
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
            continue
        if not scene.get("enabled", True):
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceTurnedOff"})
            continue
        if route_error or not target_speaker:
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": route_error or "deviceNotFound"})
            continue
        exec_error = _validate_scene_executions(executions)
        if exec_error is not None:
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": exec_error})
            continue
        dest_id = str(scene["destination_device_id"]).strip()
        dev_success = True
        for _exec_item in executions:
            pubsub_payload = {
                "action": "activate_scene",
                "scene_id": sid,
                "device_id": dest_id,
                "speaker": target_speaker,
            }
            log.info("Publishing activate_scene for scene '%s' to device '%s'", sid, dest_id)
            try:
                await pubsub_service.publish(pubsub_payload)
            except Exception as exc:
                log.error("Failed to publish activate_scene (error_type=%s)", type(exc).__name__)
                dev_success = False
                break
        if dev_success:
            if sid not in success_ids:
                success_ids.append(sid)
        else:
            errors.append({"ids": [sid], "status": "ERROR", "errorCode": "transientError"})
    return success_ids, errors


async def _execute_speaker_devices(
    speaker_ids: list[str],
    executions: Any,
    catalog_data: dict[str, Any],
    default_speaker: str,
    pubsub_service: PubSubService,
) -> tuple[list[str], list[dict[str, Any]]]:
    catalog_inputs = catalog_data.get("inputs", [])
    success_ids: list[str] = []
    error_commands: list[dict[str, Any]] = []
    exec_items = executions if isinstance(executions, list) else []
    for dev_id in speaker_ids:
        target_speaker, route_error = resolve_execute_speaker(catalog_data, dev_id, default_speaker)
        if route_error or not target_speaker:
            error_commands.append({"ids": [dev_id], "status": "ERROR", "errorCode": route_error or "deviceNotFound"})
            continue
        parsed_payloads: list[dict[str, Any]] = []
        unsupported_command: str | None = None
        invalid_parameters: InvalidCommandParameters | None = None
        for exec_item in exec_items:
            if not isinstance(exec_item, dict):
                invalid_parameters = InvalidCommandParameters("<malformed>")
                break
            cmd_name = exec_item.get("command", "")
            params = exec_item.get("params", {})
            if not isinstance(cmd_name, str):
                invalid_parameters = InvalidCommandParameters("<malformed>")
                break
            if not isinstance(params, dict):
                invalid_parameters = InvalidCommandParameters(str(cmd_name))
                break
            try:
                parsed_payloads.append(
                    parse_execute_command(cmd_name, params, target_speaker, catalog_inputs)
                )
            except UnsupportedCommandError:
                unsupported_command = cmd_name
                break
            except InvalidCommandParameters as exc:
                invalid_parameters = exc
                break
        if unsupported_command is not None:
            log.warning(
                "Rejecting unsupported Smart Home command '%s' for device '%s' (no commands published for this device)",
                unsupported_command,
                dev_id,
            )
            error_commands.append({"ids": [dev_id], "status": "ERROR", "errorCode": "notSupported"})
            continue
        if invalid_parameters is not None:
            log.warning(
                "Rejecting Google Smart Home command with invalid parameters '%s' for device '%s'",
                invalid_parameters.command,
                dev_id,
            )
            error_commands.append({"ids": [dev_id], "status": "ERROR", "errorCode": invalid_parameters.error_code})
            continue
        for pubsub_payload in parsed_payloads:
            pubsub_payload["speaker"] = target_speaker
            pubsub_payload["device_id"] = dev_id
        dev_success = True
        for pubsub_payload in parsed_payloads:
            log.info(
                "Publishing execute command for device '%s' (action=%s)",
                dev_id,
                pubsub_payload.get("action", "unknown"),
            )
            try:
                await pubsub_service.publish(pubsub_payload)
            except Exception as exc:
                log.error("Failed to publish execution to Pub/Sub (error_type=%s)", type(exc).__name__)
                dev_success = False
                break
        if dev_success:
            if dev_id not in success_ids:
                success_ids.append(dev_id)
        else:
            error_commands.append({"ids": [dev_id], "status": "ERROR", "errorCode": "transientError"})
    return success_ids, error_commands


async def handle_smart_home_request(
    body: dict[str, Any],
    settings: Settings,
    pubsub_service: PubSubService,
    catalog_store: Any | None = None,
    refresh_token_store: Any | None = None,
) -> dict[str, Any]:
    request_id = body.get("requestId", "")
    inputs = body.get("inputs", [])
    if not inputs:
        return {"requestId": request_id, "payload": {"error": "Missing inputs"}}

    intent = inputs[0].get("intent")
    log.info(f"Handling Google Smart Home intent: {intent} (requestId={request_id})")

    if intent == "action.devices.SYNC":
        catalog_data = _resolve_catalog(settings, catalog_store)
        devices = build_sync_devices(catalog_data, default_speaker=settings.default_speaker_name)
        devices.extend(build_scene_sync_devices(catalog_data))
        return {
            "requestId": request_id,
            "payload": {
                "agentUserId": "plex-personal-user",
                "devices": devices,
            },
        }

    elif intent == "action.devices.QUERY":
        catalog_data = _resolve_catalog(settings, catalog_store)
        by_id, duplicates = _scene_records_index(catalog_data)
        query_devices = inputs[0].get("payload", {}).get("devices", [])
        requested_ids = [d.get("id") for d in query_devices if isinstance(d, dict) and d.get("id")]
        device_states: dict[str, Any] = {}
        if not requested_ids:
            speaker_ids = [_device_id(s) for s in (catalog_data.get("speakers") or []) if _speaker_is_exposed(s)]
            device_states.update(_build_speaker_query_states(catalog_data, speaker_ids))
            for dev in build_scene_sync_devices(catalog_data):
                device_states[dev["id"]] = _query_scene_state(catalog_data, dev["id"], by_id, duplicates)
        else:
            speaker_ids = [dev_id for dev_id in requested_ids if not str(dev_id).startswith(SCENE_ID_PREFIX)]
            scene_ids = [dev_id for dev_id in requested_ids if str(dev_id).startswith(SCENE_ID_PREFIX)]
            if speaker_ids:
                device_states.update(_build_speaker_query_states(catalog_data, speaker_ids))
            for sid in scene_ids:
                device_states[sid] = _query_scene_state(catalog_data, sid, by_id, duplicates)
        return {"requestId": request_id, "payload": {"devices": device_states}}

    elif intent == "action.devices.EXECUTE":
        catalog_data = _resolve_catalog(settings, catalog_store)
        by_id, duplicates = _scene_records_index(catalog_data)
        commands_input = inputs[0].get("payload", {}).get("commands", [])
        success_ids: list[str] = []
        error_commands: list[dict[str, Any]] = []

        for cmd_entry in commands_input:
            if not isinstance(cmd_entry, dict):
                error_commands.append({"ids": [], "status": "ERROR", "errorCode": "hardError"})
                continue
            devices = cmd_entry.get("devices", [])
            executions = cmd_entry.get("execution", [])
            target_dev_ids = [d.get("id") for d in devices if isinstance(d, dict) and d.get("id")]
            if not target_dev_ids:
                error_commands.append({"ids": [], "status": "ERROR", "errorCode": "deviceNotFound"})
                continue
            speaker_ids = [dev_id for dev_id in target_dev_ids if not str(dev_id).startswith(SCENE_ID_PREFIX)]
            scene_ids = [str(dev_id) for dev_id in target_dev_ids if str(dev_id).startswith(SCENE_ID_PREFIX)]
            if speaker_ids:
                ok_spk, err_spk = await _execute_speaker_devices(
                    speaker_ids, executions, catalog_data, settings.default_speaker_name, pubsub_service
                )
                for dev_id in ok_spk:
                    if dev_id not in success_ids:
                        success_ids.append(dev_id)
                error_commands.extend(err_spk)
            if scene_ids:
                ok_scn, err_scn = await _execute_scene_devices(
                    scene_ids, executions, catalog_data, by_id, duplicates, settings.default_speaker_name, pubsub_service
                )
                for sid in ok_scn:
                    if sid not in success_ids:
                        success_ids.append(sid)
                error_commands.extend(err_scn)

        response_commands = []
        if success_ids:
            response_commands.append({"ids": success_ids, "status": "SUCCESS"})
        response_commands.extend(error_commands)
        if not response_commands:
            response_commands = [{"ids": [], "status": "ERROR", "errorCode": "deviceNotFound"}]
        return {"requestId": request_id, "payload": {"commands": response_commands}}

    elif intent == "action.devices.DISCONNECT":
        # Google sends DISCONNECT when the user unlinks the integration.
        # Stop Request Sync until the account is linked again.
        log.info("Google Home DISCONNECT for requestId=%s; acknowledging unlink", request_id)
        if refresh_token_store is not None:
            try:
                refresh_token_store.revoke_current()
            except Exception as exc:
                log.warning("Could not revoke Google Home refresh token: %s", exc)
        if catalog_store is not None:
            try:
                catalog_store.set_linked(False)
            except Exception as exc:
                log.warning("Could not persist unlink flag: %s", exc)
        return {"requestId": request_id}

    else:
        log.warning(f"Unknown Google Smart Home intent: {intent}")
        return {
            "requestId": request_id,
            "payload": {
                "errorCode": "notSupported",
            },
        }
