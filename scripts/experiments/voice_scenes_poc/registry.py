"""Persistent local Voice Scene registry and sanitized cloud projection."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plex_cast_bridge import catalog_store
from plex_cast_bridge.speaker_registry import (
    find_by_google_home_id,
    is_cast_group,
    is_google_home_exposed,
    speaker_playback_target,
)

SCENE_ID_PREFIX = "plex-scene:"
DEFAULT_MAX_SYNCED_SCENES = 25
POC_SELECTION_TYPES = {"library_shuffle", "preferred_artist"}
SUPPORTED_SAFETY_POLICIES = {"idle_only"}
LOCAL_ONLY_SCENE_KEYS = {
    "selection_type",
    "selection_params",
    "safety_policy",
    "created_at",
    "updated_at",
    "sync_status",
    "last_sync_error",
    "last_synced_fingerprint",
}
_MAX_NAME_LEN = 80
_MAX_ARTIST_LEN = 160
_MAX_TRACKS_LIMIT = 50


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
        raise ValueError(f"Scene name must be 1–{_MAX_NAME_LEN} characters")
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
            raise ValueError(f"Nickname must be 1–{_MAX_NAME_LEN} characters")
        key = _norm(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _validate_selection(selection_type: Any, selection_params: Any) -> tuple[str, dict[str, Any]]:
    if selection_type not in POC_SELECTION_TYPES:
        raise ValueError(f"Unsupported POC selection_type: {selection_type!r}")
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
        raise ValueError(f"Preferred artist must be 1–{_MAX_ARTIST_LEN} characters")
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
        path: Path,
        *,
        max_synced_scenes: int = DEFAULT_MAX_SYNCED_SCENES,
    ):
        if isinstance(max_synced_scenes, bool) or max_synced_scenes < 1:
            raise ValueError("max_synced_scenes must be a positive integer")
        self.path = Path(path)
        self.max_synced_scenes = int(max_synced_scenes)
        self._lock = threading.RLock()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": 1, "scenes": []}
        data = json.loads(self.path.read_text(encoding="utf-8"))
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
            out = [
                copy.deepcopy(rec)
                for rec in data["scenes"]
                if include_deleted or not rec.get("deleted")
            ]
            return out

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

    def sync_fingerprint(self, speakers: list[dict[str, Any]]) -> str:
        """Hash only Google Home SYNC-relevant fields so local rule/library edits don't resync."""
        with self._lock:
            data = self._load_unlocked()
        rows: list[dict[str, Any]] = []
        for rec in data["scenes"]:
            if rec.get("deleted") or not rec.get("google_home_visible"):
                continue
            spk = find_by_google_home_id(speakers, rec.get("destination_device_id"))
            if spk is None or spk.get("removed") or not is_google_home_exposed(spk):
                continue
            rows.append(
                {
                    "id": rec["scene_id"],
                    "name": rec["name"],
                    "nicknames": rec.get("nicknames") or [rec["name"]],
                    "destination_device_id": rec["destination_device_id"],
                    "speaker_name": speaker_playback_target(spk) or "",
                    "room_hint": rec.get("room_hint") or "",
                    "enabled": bool(rec.get("enabled", True)),
                }
            )
        rows.sort(key=lambda item: item["id"])
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def build_sanitized_cloud_scenes(self, speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Project only public/opaque Google Home SYNC metadata; keep selection rules local."""
        with self._lock:
            data = self._load_unlocked()
        out: list[dict[str, Any]] = []
        for rec in data["scenes"]:
            if rec.get("deleted") or not rec.get("google_home_visible"):
                continue
            spk = find_by_google_home_id(speakers, rec.get("destination_device_id"))
            if spk is None or spk.get("removed") or not is_google_home_exposed(spk):
                continue
            out.append(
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
            )
        return out[: self.max_synced_scenes]

    def mark_sync_result(
        self,
        *,
        status: str,
        fingerprint: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            data = self._load_unlocked()
            now = _utcnow_iso()
            for rec in data["scenes"]:
                if rec.get("deleted"):
                    rec["sync_status"] = "deleted"
                    rec["last_sync_error"] = None
                elif not rec.get("google_home_visible"):
                    rec["sync_status"] = "not_exposed"
                    rec["last_sync_error"] = None
                else:
                    rec["sync_status"] = status
                    rec["last_sync_error"] = error
                    if status == "synced" and fingerprint is not None:
                        rec["last_synced_fingerprint"] = fingerprint
                    rec["updated_at"] = rec.get("updated_at") or now
            self._save_unlocked(data)


def sanitize_cloud_catalog_with_scenes(
    base_catalog: dict[str, Any],
    speakers: list[dict[str, Any]],
    registry: VoiceSceneRegistry,
) -> dict[str, Any]:
    """Produce a sanitized cloud catalog containing opaque Voice Scene metadata only."""
    cleaned = catalog_store.sanitize_cloud_catalog(base_catalog)
    scenes = registry.build_sanitized_cloud_scenes(speakers)
    sanitized_scenes = [
        {k: v for k, v in scene.items() if k not in LOCAL_ONLY_SCENE_KEYS}
        for scene in scenes
    ]
    cleaned["voice_scenes"] = sanitized_scenes
    return cleaned
