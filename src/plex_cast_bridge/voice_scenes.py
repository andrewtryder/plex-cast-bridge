"""Persistent local Voice Scene registry and idle-safe executor."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import random
import secrets
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from . import activity, catalog_store
from .speaker_registry import (
    find_by_google_home_id,
    is_cast_group,
    is_google_home_exposed,
    speaker_playback_target,
)
from .voice_cold_start import (
    PubSubMessageDeduper,
    _queue_snapshot,
    inspect_cast_session,
)

log = logging.getLogger(__name__)

SCENE_ID_PREFIX = "plex-scene:"
DEFAULT_MAX_SYNCED_SCENES = 25
POC_SELECTION_TYPES = {"library_shuffle", "preferred_artist"}
SUPPORTED_SAFETY_POLICIES = {"idle_only"}
LOCAL_ONLY_SCENE_KEYS = {
    "selection_type",
    "selection_params",
    "safety_policy",
    "dry_run",
    "created_at",
    "updated_at",
    "sync_status",
    "last_sync_error",
    "last_synced_fingerprint",
}
_FORBIDDEN_SCENE_PAYLOAD_KEYS = {"query", "volume", "relative_volume", "mute"}
_MAX_NAME_LEN = 80
_MAX_ARTIST_LEN = 160
_MAX_TRACKS_LIMIT = 50


def default_registry_path() -> Path:
    return catalog_store.DATA_DIR / "voice_scenes.json"


def _utcnow_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _norm(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def new_scene_id() -> str:
    return f"{SCENE_ID_PREFIX}{secrets.token_hex(8)}"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _validate_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str):
        raise ValueError("Scene name must be a string")
    name = " ".join(raw_name.split())
    if not name or len(name) > _MAX_NAME_LEN:
        raise ValueError(f"Scene name must be 1-{_MAX_NAME_LEN} characters")
    return name


def _normalize_nicknames(name: str, raw_nicknames: Any) -> list[str]:
    if raw_nicknames is None:
        return [name]
    if not isinstance(raw_nicknames, list):
        raise ValueError("nicknames must be a list of strings")
    seen = {_norm(name)}
    out = [name]
    for item in raw_nicknames:
        if not isinstance(item, str):
            raise ValueError("Each nickname must be a string")
        cleaned = " ".join(item.split())
        if not cleaned or len(cleaned) > _MAX_NAME_LEN:
            raise ValueError(f"Nickname must be 1-{_MAX_NAME_LEN} characters")
        key = _norm(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _validate_selection(selection_type: Any, selection_params: Any) -> tuple[str, dict[str, Any]]:
    if selection_type not in POC_SELECTION_TYPES:
        raise ValueError(f"Unsupported selection_type: {selection_type!r}")
    if selection_params is None:
        params: dict[str, Any] = {}
    elif isinstance(selection_params, dict):
        params = dict(selection_params)
    else:
        raise ValueError("selection_params must be a dictionary")

    raw_max = params.get("max_tracks", 25)
    if isinstance(raw_max, bool) or not isinstance(raw_max, int) or not 1 <= raw_max <= _MAX_TRACKS_LIMIT:
        raise ValueError(f"max_tracks must be an integer between 1 and {_MAX_TRACKS_LIMIT}")

    if selection_type == "library_shuffle":
        return selection_type, {"max_tracks": raw_max}

    artist = str(params.get("artist") or "").strip()
    if not artist or len(artist) > _MAX_ARTIST_LEN:
        raise ValueError(f"Preferred artist must be 1-{_MAX_ARTIST_LEN} characters")
    return selection_type, {"artist": artist, "max_tracks": raw_max}


def _validate_destination_speaker(
    speakers: list[dict[str, Any]],
    destination_device_id: str,
) -> dict[str, Any]:
    if not isinstance(destination_device_id, str) or not destination_device_id.strip():
        raise ValueError("destination_device_id is required")
    speaker = find_by_google_home_id(speakers, destination_device_id.strip())
    if speaker is None or speaker.get("removed"):
        raise ValueError("Destination speaker does not exist")
    if not is_google_home_exposed(speaker):
        raise ValueError("Destination speaker is not exposed to Google Home")
    if (
        speaker.get("is_group")
        or str(speaker.get("kind") or "").strip().casefold() == "group"
        or is_cast_group(speaker.get("model"), speaker_playback_target(speaker) or speaker.get("name"))
    ):
        raise ValueError("Cast Groups are not valid Voice Scene destinations in this POC")
    if not speaker_playback_target(speaker):
        raise ValueError("Destination speaker has no valid playback target")
    return speaker


def _exposed_speaker_names(speakers: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for spk in speakers:
        if not is_google_home_exposed(spk):
            continue
        for candidate in [
            spk.get("google_home_name"),
            spk.get("name"),
            *(spk.get("nicknames") or []),
        ]:
            if isinstance(candidate, str) and candidate.strip():
                names.add(_norm(candidate))
    return names


class VoiceSceneRegistry:
    """Thread-safe persistent local registry for user-approved Voice Scenes."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        max_synced_scenes: int = DEFAULT_MAX_SYNCED_SCENES,
    ):
        if isinstance(max_synced_scenes, bool) or max_synced_scenes < 1:
            raise ValueError("max_synced_scenes must be a positive integer")
        self._path = Path(path) if path is not None else None
        self.max_synced_scenes = int(max_synced_scenes)
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else default_registry_path()

    def _load_unlocked(self) -> dict[str, Any]:
        target = self.path
        if not target.exists():
            return {"schema_version": 1, "scenes": []}
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("scenes"), list):
            raise ValueError("Corrupted voice scene registry")
        seen_ids: set[str] = set()
        for rec in data["scenes"]:
            if not isinstance(rec, dict):
                raise ValueError("Corrupted voice scene record")
            sid = rec.get("scene_id")
            if not isinstance(sid, str) or not sid.startswith(SCENE_ID_PREFIX):
                raise ValueError(f"Invalid scene_id in registry: {sid!r}")
            if sid in seen_ids:
                raise ValueError(f"Duplicate scene_id in registry: {sid!r}")
            seen_ids.add(sid)
        return data

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        _atomic_write_json(self.path, data)

    def _check_name_conflicts(
        self,
        scenes: list[dict[str, Any]],
        speakers: list[dict[str, Any]],
        nicknames: list[str],
        *,
        exclude_scene_id: str | None = None,
    ) -> None:
        candidate_keys = {_norm(n) for n in nicknames}
        speaker_names = _exposed_speaker_names(speakers)
        if candidate_keys & speaker_names:
            raise ValueError("Scene name conflicts with an existing Google Home speaker name")
        for existing in scenes:
            if existing.get("deleted") or existing.get("scene_id") == exclude_scene_id:
                continue
            existing_keys = {
                _norm(existing.get("name")),
                *(_norm(n) for n in (existing.get("nicknames") or [])),
            }
            if candidate_keys & existing_keys:
                raise ValueError("Scene name or nickname conflicts with an existing scene")

    def _check_sync_cap(self, scenes: list[dict[str, Any]]) -> None:
        visible_count = sum(
            1
            for rec in scenes
            if not rec.get("deleted") and bool(rec.get("google_home_visible"))
        )
        if visible_count > self.max_synced_scenes:
            raise ValueError(f"Cannot exceed {self.max_synced_scenes} Google Home synced scenes")

    def list_scenes(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            data = self._load_unlocked()
            return [
                copy.deepcopy(rec)
                for rec in data["scenes"]
                if include_deleted or not rec.get("deleted")
            ]

    def get_scene(self, scene_id: str, *, include_deleted: bool = False) -> dict[str, Any] | None:
        with self._lock:
            data = self._load_unlocked()
            for rec in data["scenes"]:
                if rec.get("scene_id") == scene_id:
                    if rec.get("deleted") and not include_deleted:
                        return None
                    return copy.deepcopy(rec)
            return None

    def create_scene(
        self,
        *,
        name: str,
        destination_device_id: str,
        selection_type: str,
        selection_params: dict[str, Any] | None = None,
        speakers: list[dict[str, Any]],
        nicknames: list[str] | None = None,
        room_hint: str | None = None,
        enabled: bool = True,
        google_home_visible: bool = True,
        safety_policy: str = "idle_only",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        clean_name = _validate_name(name)
        clean_nicks = _normalize_nicknames(clean_name, nicknames)
        sel_type, sel_params = _validate_selection(selection_type, selection_params)
        if safety_policy not in SUPPORTED_SAFETY_POLICIES:
            raise ValueError(f"Unsupported safety_policy: {safety_policy!r}")
        speaker = _validate_destination_speaker(speakers, destination_device_id)
        resolved_room = (
            room_hint.strip()
            if isinstance(room_hint, str) and room_hint.strip()
            else (speaker.get("room_hint") or speaker.get("roomHint") or "").strip() or None
        )

        with self._lock:
            data = self._load_unlocked()
            existing_ids = {rec["scene_id"] for rec in data["scenes"]}
            self._check_name_conflicts(data["scenes"], speakers, clean_nicks)
            sid = new_scene_id()
            while sid in existing_ids:
                sid = new_scene_id()
            now = _utcnow_iso()
            record = {
                "scene_id": sid,
                "name": clean_name,
                "nicknames": clean_nicks,
                "enabled": bool(enabled),
                "google_home_visible": bool(google_home_visible),
                "destination_device_id": destination_device_id.strip(),
                "room_hint": resolved_room,
                "selection_type": sel_type,
                "selection_params": sel_params,
                "safety_policy": safety_policy,
                "dry_run": bool(dry_run),
                "created_at": now,
                "updated_at": now,
                "deleted": False,
                "sync_status": "pending" if google_home_visible else "not_exposed",
                "last_sync_error": None,
                "last_synced_fingerprint": None,
            }
            candidate_scenes = [*data["scenes"], record]
            self._check_sync_cap(candidate_scenes)
            data["scenes"] = candidate_scenes
            self._save_unlocked(data)
            return copy.deepcopy(record)

    def update_scene(
        self,
        scene_id: str,
        *,
        speakers: list[dict[str, Any]],
        name: str | None = None,
        nicknames: list[str] | None = None,
        destination_device_id: str | None = None,
        room_hint: str | None = None,
        enabled: bool | None = None,
        google_home_visible: bool | None = None,
        selection_type: str | None = None,
        selection_params: dict[str, Any] | None = None,
        safety_policy: str | None = None,
        dry_run: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            idx = next(
                (i for i, rec in enumerate(data["scenes"]) if rec.get("scene_id") == scene_id),
                None,
            )
            if idx is None or data["scenes"][idx].get("deleted"):
                raise KeyError(scene_id)
            rec = copy.deepcopy(data["scenes"][idx])

            new_name = _validate_name(name) if name is not None else rec["name"]
            raw_nicks = nicknames if nicknames is not None else (
                [new_name, *[n for n in rec.get("nicknames", []) if _norm(n) != _norm(rec["name"])]]
                if name is not None
                else rec.get("nicknames")
            )
            new_nicks = _normalize_nicknames(new_name, raw_nicks)
            self._check_name_conflicts(
                data["scenes"],
                speakers,
                new_nicks,
                exclude_scene_id=scene_id,
            )

            new_dest = (
                destination_device_id.strip()
                if destination_device_id is not None
                else rec["destination_device_id"]
            )
            speaker = _validate_destination_speaker(speakers, new_dest)
            new_sel_type = selection_type if selection_type is not None else rec["selection_type"]
            new_sel_params = selection_params if selection_params is not None else rec["selection_params"]
            sel_type, sel_params = _validate_selection(new_sel_type, new_sel_params)
            if safety_policy is not None and safety_policy not in SUPPORTED_SAFETY_POLICIES:
                raise ValueError(f"Unsupported safety_policy: {safety_policy!r}")

            if room_hint is not None:
                resolved_room = room_hint.strip() or None
            elif destination_device_id is not None:
                resolved_room = (speaker.get("room_hint") or speaker.get("roomHint") or "").strip() or None
            else:
                resolved_room = rec.get("room_hint")

            sync_fields_before = (
                rec["name"],
                rec["nicknames"],
                rec["destination_device_id"],
                rec.get("room_hint"),
                rec["enabled"],
                rec["google_home_visible"],
            )
            rec["name"] = new_name
            rec["nicknames"] = new_nicks
            rec["destination_device_id"] = new_dest
            rec["room_hint"] = resolved_room
            if enabled is not None:
                rec["enabled"] = bool(enabled)
            if google_home_visible is not None:
                rec["google_home_visible"] = bool(google_home_visible)
            rec["selection_type"] = sel_type
            rec["selection_params"] = sel_params
            if safety_policy is not None:
                rec["safety_policy"] = safety_policy
            if dry_run is not None:
                rec["dry_run"] = bool(dry_run)
            rec["updated_at"] = _utcnow_iso()

            sync_fields_after = (
                rec["name"],
                rec["nicknames"],
                rec["destination_device_id"],
                rec.get("room_hint"),
                rec["enabled"],
                rec["google_home_visible"],
            )
            if not rec["google_home_visible"]:
                rec["sync_status"] = "not_exposed"
                rec["last_sync_error"] = None
            elif sync_fields_after != sync_fields_before:
                rec["sync_status"] = "pending"
                rec["last_sync_error"] = None

            updated = list(data["scenes"])
            updated[idx] = rec
            self._check_sync_cap(updated)
            data["scenes"] = updated
            self._save_unlocked(data)
            return copy.deepcopy(rec)

    def delete_scene(self, scene_id: str) -> dict[str, Any]:
        with self._lock:
            data = self._load_unlocked()
            idx = next(
                (i for i, rec in enumerate(data["scenes"]) if rec.get("scene_id") == scene_id),
                None,
            )
            if idx is None or data["scenes"][idx].get("deleted"):
                raise KeyError(scene_id)
            rec = copy.deepcopy(data["scenes"][idx])
            rec["deleted"] = True
            rec["enabled"] = False
            rec["google_home_visible"] = False
            rec["sync_status"] = "deleted"
            rec["updated_at"] = _utcnow_iso()
            data["scenes"][idx] = rec
            self._save_unlocked(data)
            return copy.deepcopy(rec)

    def _visible_rows(self, speakers: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        with self._lock:
            data = self._load_unlocked()
        rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for rec in data["scenes"]:
            if rec.get("deleted") or not rec.get("google_home_visible"):
                continue
            spk = find_by_google_home_id(speakers, rec.get("destination_device_id"))
            if spk is None or spk.get("removed") or not is_google_home_exposed(spk):
                continue
            rows.append((rec, spk))
        return rows[: self.max_synced_scenes]

    def sync_fingerprint(self, speakers: list[dict[str, Any]]) -> str:
        """Hash only Google Home SYNC-relevant fields; empty string when no visible scenes."""
        visible = self._visible_rows(speakers)
        if not visible:
            return ""
        rows = [
            {
                "id": rec["scene_id"],
                "name": rec["name"],
                "nicknames": rec.get("nicknames") or [rec["name"]],
                "destination_device_id": rec["destination_device_id"],
                "speaker_name": speaker_playback_target(spk) or "",
                "room_hint": rec.get("room_hint") or "",
                "enabled": bool(rec.get("enabled", True)),
            }
            for rec, spk in visible
        ]
        rows.sort(key=lambda item: item["id"])
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def build_sanitized_cloud_scenes(self, speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Project only public/opaque Google Home SYNC metadata; keep selection rules local."""
        return [
            {
                "id": rec["scene_id"],
                "name": rec["name"],
                "nicknames": list(rec.get("nicknames") or [rec["name"]]),
                "room_hint": rec.get("room_hint"),
                "destination_device_id": rec["destination_device_id"],
                "speaker_name": speaker_playback_target(spk),
                "enabled": bool(rec.get("enabled", True)),
                "google_home_visible": True,
                "deleted": False,
                "scene_reversible": False,
            }
            for rec, spk in self._visible_rows(speakers)
        ]


def validate_scene_pubsub_message(data: Any) -> dict[str, Any]:
    """Validate an incoming activate_scene Pub/Sub payload before dispatch."""
    if not isinstance(data, dict):
        raise ValueError("Pub/Sub payload must be a JSON object")
    if data.get("action") != "activate_scene":
        raise ValueError("Invalid action for scene executor")
    scene_id = data.get("scene_id")
    device_id = data.get("device_id")
    if not isinstance(scene_id, str) or not scene_id.startswith(SCENE_ID_PREFIX):
        raise ValueError("Invalid scene_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("Invalid device_id")
    if any(key in data for key in _FORBIDDEN_SCENE_PAYLOAD_KEYS):
        raise ValueError("Forbidden parameter in activate_scene message")
    return {
        "action": "activate_scene",
        "scene_id": scene_id.strip(),
        "device_id": device_id.strip(),
        "speaker": data.get("speaker"),
    }


def _resolve_scene_tracks(plex: Any, scene: dict[str, Any]) -> list[Any]:
    sel_type = scene.get("selection_type")
    params = scene.get("selection_params") or {}
    max_tracks = int(params.get("max_tracks") or 25)
    if sel_type == "library_shuffle":
        return list(plex.library.search(libtype="track", sort="random", maxresults=max_tracks))
    if sel_type == "preferred_artist":
        artist_name = str(params.get("artist") or "").strip()
        matches = [
            artist
            for artist in getattr(plex, "artists", ())
            if str(getattr(artist, "title", "")).casefold() == artist_name.casefold()
        ]
        if not artist_name or len(matches) != 1:
            raise ValueError("Preferred artist is missing or ambiguous")
        tracks = list(matches[0].tracks(maxresults=max_tracks))
        random.shuffle(tracks)
        return tracks
    raise ValueError("Unsupported selection_type")


class VoiceSceneExecutor:
    """Resolves Voice Scene activations locally with idle-only, group, and dedupe guards."""

    def __init__(
        self,
        *,
        cast: Any,
        plex_provider: Callable[[], Any],
        registry: VoiceSceneRegistry | None = None,
        speakers_provider: Callable[[], list[dict[str, Any]]] | None = None,
        inspector=inspect_cast_session,
        message_deduper: PubSubMessageDeduper | None = None,
        duplicate_window: float = 20.0,
        force_dry_run: bool = False,
    ):
        self.registry = registry or VoiceSceneRegistry()
        self.speakers_provider = speakers_provider or catalog_store.list_speaker_records
        self.cast = cast
        self.plex_provider = plex_provider
        self.inspector = inspector
        self.message_deduper = message_deduper or PubSubMessageDeduper()
        self.duplicate_window = duplicate_window
        self.force_dry_run = bool(force_dry_run)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._started: dict[str, float] = {}

    def test_selection(self, scene_id: str) -> dict[str, Any]:
        """Resolve a scene's tracks for preview without touching Cast."""
        scene = self.registry.get_scene(scene_id, include_deleted=False)
        if scene is None:
            raise KeyError(scene_id)
        plex = self.plex_provider()
        if plex is None:
            raise ValueError("Plex is not connected")
        tracks = _resolve_scene_tracks(plex, scene)
        if not tracks:
            raise ValueError("Scene selection returned no tracks")
        return {
            "scene_id": scene_id,
            "name": scene["name"],
            "selection_type": scene["selection_type"],
            "dry_run": bool(self.force_dry_run or scene.get("dry_run", True)),
            "track_count": len(tracks),
            "tracks": [
                {
                    "title": getattr(t, "title", ""),
                    "artist": getattr(t, "grandparentTitle", ""),
                    "album": getattr(t, "parentTitle", ""),
                }
                for t in tracks[:10]
            ],
        }

    def execute_pubsub_message(
        self,
        payload: Any,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            msg = validate_scene_pubsub_message(payload)
        except ValueError:
            log.warning("Rejected malformed activate_scene payload")
            activity.record("Google Home", "voice scene malformed rejected")
            return {"status": "malformed_rejected"}

        scene_id = msg["scene_id"]
        device_id = msg["device_id"]
        scene = self.registry.get_scene(scene_id, include_deleted=True)
        if scene is None:
            return {"status": "scene_not_found", "scene_id": scene_id}
        if scene.get("deleted"):
            return {"status": "scene_deleted", "scene_id": scene_id}
        if not scene.get("enabled", True):
            return {"status": "scene_disabled", "scene_id": scene_id}
        if scene.get("destination_device_id") != device_id:
            return {"status": "destination_mismatch", "scene_id": scene_id, "device_id": device_id}

        record = find_by_google_home_id(self.speakers_provider(), device_id)
        if (
            not record
            or record.get("removed")
            or not record.get("enabled", True)
            or not record.get("google_home_visible", False)
        ):
            return {"status": "destination_unavailable", "scene_id": scene_id, "device_id": device_id}
        if (
            record.get("is_group")
            or str(record.get("kind") or "").strip().casefold() == "group"
            or is_cast_group(record.get("model"), record.get("speaker_name") or record.get("name"))
        ):
            return {"status": "group_target_rejected", "scene_id": scene_id, "device_id": device_id}

        dry_run = bool(self.force_dry_run or scene.get("dry_run", True))
        speaker_label = record.get("speaker_name")

        with self._guard:
            lock = self._locks.setdefault(device_id, threading.Lock())

        with lock:
            if message_id and self.message_deduper.is_reserved(message_id):
                activity.record("Google Home", "duplicate voice scene suppressed", speaker_label)
                return {"status": "duplicate_suppressed", "scene_id": scene_id, "device_id": device_id}

            activity.record("Google Home", "voice scene requested", speaker_label)
            speaker = self.cast.get_device(device_id)
            expected_uuid = str(record.get("cast_uuid") or "").strip().lower()
            actual_uuid = str(getattr(getattr(speaker, "cast", None), "uuid", "") or "").strip().lower()
            if expected_uuid and actual_uuid != expected_uuid:
                return {"status": "cast_uuid_mismatch", "scene_id": scene_id, "device_id": device_id}

            state = self.inspector(speaker)
            if state.classification != "idle":
                activity.record("Google Home", f"voice scene skipped: {state.classification}", speaker_label)
                return {
                    "status": f"skipped_{state.classification}",
                    "scene_id": scene_id,
                    "device_id": device_id,
                }

            if (
                not dry_run
                and time.monotonic() - self._started.get(device_id, 0) < self.duplicate_window
            ):
                return {"status": "duplicate_suppressed", "scene_id": scene_id, "device_id": device_id}

            plex = self.plex_provider()
            if plex is None:
                return {"status": "plex_unavailable", "scene_id": scene_id, "device_id": device_id}
            initial_generation = state.queue_generation

            try:
                tracks = _resolve_scene_tracks(plex, scene)
            except Exception as exc:
                log.warning(
                    "Voice scene selection failed scene_id=%s device_id=%s error=%s",
                    scene_id,
                    device_id,
                    type(exc).__name__,
                )
                return {"status": "selection_failed", "scene_id": scene_id, "device_id": device_id}

            if self.plex_provider() is not plex:
                return {"status": "plex_changed", "scene_id": scene_id, "device_id": device_id}
            if not tracks:
                return {"status": "selection_empty", "scene_id": scene_id, "device_id": device_id}

            state = self.inspector(speaker)
            if state.classification != "idle":
                return {
                    "status": f"revalidation_{state.classification}",
                    "scene_id": scene_id,
                    "device_id": device_id,
                }
            if state.queue_generation != initial_generation:
                return {"status": "queue_changed", "scene_id": scene_id, "device_id": device_id}
            if self.plex_provider() is not plex:
                return {"status": "plex_changed", "scene_id": scene_id, "device_id": device_id}

            queue_lock = getattr(speaker, "lock", None)
            if queue_lock is None:
                return {"status": "queue_unavailable", "scene_id": scene_id, "device_id": device_id}

            with queue_lock:
                queue = _queue_snapshot(speaker)
                if queue.generation != initial_generation or queue.has_unresolved_queue_state:
                    return {"status": "queue_changed", "scene_id": scene_id, "device_id": device_id}
                media_status = getattr(speaker.cast.media_controller, "status", None)
                if (
                    getattr(media_status, "media_session_id", None) is not None
                    or str(getattr(media_status, "player_state", "UNKNOWN")).upper()
                    in {"PLAYING", "PAUSED", "BUFFERING"}
                ):
                    return {"status": "cast_state_changed", "scene_id": scene_id, "device_id": device_id}
                receiver_status = getattr(speaker.cast, "status", None)
                if (
                    getattr(receiver_status, "app_id", None) != state.receiver_app_id
                    or getattr(receiver_status, "is_stand_by", None) != state.receiver_is_standby
                ):
                    return {"status": "cast_state_changed", "scene_id": scene_id, "device_id": device_id}
                group_state = getattr(speaker, "cast_group_state", None)
                if group_state is not None:
                    group_classification = group_state.classify(getattr(speaker.cast, "uuid", None))
                    if group_classification != "clear":
                        return {
                            "status": f"group_{group_classification}",
                            "scene_id": scene_id,
                            "device_id": device_id,
                        }
                if self.plex_provider() is not plex:
                    return {"status": "plex_changed", "scene_id": scene_id, "device_id": device_id}

                if dry_run:
                    log.info(
                        "Voice scene dry-run ready scene_id=%s device_id=%s track_count=%d",
                        scene_id,
                        device_id,
                        len(tracks),
                    )
                    activity.record("Google Home", "voice scene dry-run ready", speaker_label)
                    return {
                        "status": "dry_run_ready",
                        "scene_id": scene_id,
                        "device_id": device_id,
                        "selection_type": scene["selection_type"],
                        "track_count": len(tracks),
                    }

                if message_id and not self.message_deduper.reserve(message_id):
                    return {"status": "duplicate_suppressed", "scene_id": scene_id, "device_id": device_id}
                self._started[device_id] = time.monotonic()
                try:
                    speaker.replace(tracks, repeat=False)
                except Exception as exc:
                    log.warning(
                        "Voice scene playback failed scene_id=%s device_id=%s error=%s",
                        scene_id,
                        device_id,
                        type(exc).__name__,
                    )
                    activity.record("Google Home", "voice scene failed", speaker_label)
                    return {"status": "failed", "scene_id": scene_id, "device_id": device_id}

            log.info(
                "Voice scene initiated scene_id=%s device_id=%s track_count=%d",
                scene_id,
                device_id,
                len(tracks),
            )
            activity.record("Google Home", "voice scene initiated", speaker_label)
            return {
                "status": "initiated",
                "scene_id": scene_id,
                "device_id": device_id,
                "track_count": len(tracks),
            }
