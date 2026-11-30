"""Persistent local Voice Scene registry and idle-safe executor."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from . import activity, catalog_store
from .scene_templates import (
    BUILTIN_SCENE_TEMPLATES,
    BUILTIN_TEMPLATE_ORDER,
    default_params_for_template,
    resolve_scene_selection,
    validate_scene_selection,
)
from .speaker_registry import (
    find_by_google_home_id,
    is_cast_group,
    is_google_home_exposed,
    speaker_playback_target,
)
from .voice_cold_start import (
    DEFAULT_MEDIA_RECEIVER_APP_ID,
    CastSession,
    MEDIA_NAMESPACE,
    PubSubMessageDeduper,
    _CallbackResult,
    _fresh_media_response,
    _queue_snapshot,
)

log = logging.getLogger(__name__)

BACKDROP_APP_ID = "E8C28D3C"
SCENE_ID_PREFIX = "plex-scene:"
DEFAULT_MAX_SYNCED_SCENES = 25
POC_SELECTION_TYPES = {"library_shuffle", "preferred_artist"}
SUPPORTED_SAFETY_POLICIES = {"idle_only", "idle_or_plex_owned"}
LOCAL_ONLY_SCENE_KEYS = {
    "scene_kind",
    "template_key",
    "destination_override",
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
_UNSET = object()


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
    return validate_scene_selection(selection_type, selection_params)


def _default_builtin_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "default_destination_device_id": None,
        "default_safety_policy": "idle_only",
        "default_dry_run": True,
    }


def _normalize_builtin_config(raw: Any) -> dict[str, Any]:
    cfg = _default_builtin_config()
    if not isinstance(raw, dict):
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = bool(raw.get("enabled", False))
    dest = raw.get("default_destination_device_id")
    if isinstance(dest, str) and dest.strip():
        cfg["default_destination_device_id"] = dest.strip()
    policy = raw.get("default_safety_policy")
    if isinstance(policy, str) and policy in SUPPORTED_SAFETY_POLICIES:
        cfg["default_safety_policy"] = policy
    if "default_dry_run" in raw:
        cfg["default_dry_run"] = bool(raw.get("default_dry_run", True))
    return cfg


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
            return {"schema_version": 2, "builtin_config": _default_builtin_config(), "scenes": []}
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("scenes"), list):
            raise ValueError("Corrupted voice scene registry")
        seen_ids: set[str] = set()
        seen_builtin_keys: set[str] = set()
        normalized_scenes: list[dict[str, Any]] = []
        for raw_rec in data["scenes"]:
            if not isinstance(raw_rec, dict):
                raise ValueError("Corrupted voice scene record")
            sid = raw_rec.get("scene_id")
            if not isinstance(sid, str) or not sid.startswith(SCENE_ID_PREFIX):
                raise ValueError(f"Invalid scene_id in registry: {sid!r}")
            if sid in seen_ids:
                raise ValueError(f"Duplicate scene_id in registry: {sid!r}")
            seen_ids.add(sid)
            rec = copy.deepcopy(raw_rec)
            rec.setdefault("scene_kind", "custom")
            rec.setdefault("template_key", None)
            rec.setdefault("destination_override", False)
            if rec.get("scene_kind") == "builtin" and not rec.get("deleted"):
                tkey = rec.get("template_key")
                if tkey not in BUILTIN_SCENE_TEMPLATES:
                    raise ValueError(f"Invalid builtin template_key in registry: {tkey!r}")
                if tkey in seen_builtin_keys:
                    raise ValueError(f"Duplicate active builtin template in registry: {tkey!r}")
                seen_builtin_keys.add(tkey)
            normalized_scenes.append(rec)
        return {
            "schema_version": max(2, int(data.get("schema_version") or 2)),
            "builtin_config": _normalize_builtin_config(data.get("builtin_config")),
            "scenes": normalized_scenes,
        }

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        _atomic_write_json(self.path, data)

    def get_builtin_config(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._load_unlocked()["builtin_config"])

    @staticmethod
    def _effective_enabled(rec: dict[str, Any], builtin_config: dict[str, Any]) -> bool:
        if not bool(rec.get("enabled", True)):
            return False
        if rec.get("scene_kind") == "builtin" and not bool(builtin_config.get("enabled", False)):
            return False
        return True

    @staticmethod
    def _sync_tuple(rec: dict[str, Any]) -> tuple[Any, ...]:
        return (
            rec.get("name"),
            list(rec.get("nicknames") or []),
            rec.get("destination_device_id"),
            rec.get("room_hint"),
            bool(rec.get("enabled", True)),
            bool(rec.get("google_home_visible", False)),
        )

    @staticmethod
    def _speaker_room(speaker: dict[str, Any]) -> str | None:
        return (speaker.get("room_hint") or speaker.get("roomHint") or "").strip() or None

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

    def list_scenes(
        self,
        *,
        include_deleted: bool = False,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            data = self._load_unlocked()
            out: list[dict[str, Any]] = []
            for rec in data["scenes"]:
                if not include_deleted and rec.get("deleted"):
                    continue
                if kind is not None and rec.get("scene_kind", "custom") != kind:
                    continue
                out.append(copy.deepcopy(rec))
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
            else self._speaker_room(speaker)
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
                "scene_kind": "custom",
                "template_key": None,
                "destination_override": False,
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
                resolved_room = self._speaker_room(speaker)
            else:
                resolved_room = rec.get("room_hint")

            sync_fields_before = self._sync_tuple(rec)
            rec["name"] = new_name
            rec["nicknames"] = new_nicks
            rec["destination_device_id"] = new_dest
            if rec.get("scene_kind") == "builtin" and destination_device_id is not None:
                rec["destination_override"] = (
                    new_dest != data["builtin_config"].get("default_destination_device_id")
                )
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

            sync_fields_after = self._sync_tuple(rec)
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

    def configure_builtin_templates(
        self,
        *,
        speakers: list[dict[str, Any]],
        enabled: bool | None = None,
        default_destination_device_id: Any = _UNSET,
        default_safety_policy: str | None = None,
        default_dry_run: bool | None = None,
        templates: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Idempotently configure global defaults and built-in scene templates."""
        with self._lock:
            before_data = self._load_unlocked()
            data = copy.deepcopy(before_data)
            cfg = copy.deepcopy(data["builtin_config"])
            global_enabled_before = bool(cfg.get("enabled", False))
            old_default_dest = cfg.get("default_destination_device_id")

            if enabled is not None:
                cfg["enabled"] = bool(enabled)
            if default_safety_policy is not None:
                if default_safety_policy not in SUPPORTED_SAFETY_POLICIES:
                    raise ValueError(f"Unsupported safety_policy: {default_safety_policy!r}")
                cfg["default_safety_policy"] = default_safety_policy
            if default_dry_run is not None:
                cfg["default_dry_run"] = bool(default_dry_run)

            default_speaker_obj: dict[str, Any] | None = None
            if default_destination_device_id is not _UNSET:
                if default_destination_device_id is None:
                    cfg["default_destination_device_id"] = None
                else:
                    default_speaker_obj = _validate_destination_speaker(
                        speakers, str(default_destination_device_id)
                    )
                    cfg["default_destination_device_id"] = str(default_destination_device_id).strip()
            elif cfg.get("default_destination_device_id"):
                try:
                    default_speaker_obj = _validate_destination_speaker(
                        speakers, str(cfg["default_destination_device_id"])
                    )
                except ValueError:
                    default_speaker_obj = None

            scenes = copy.deepcopy(data["scenes"])
            now = _utcnow_iso()
            existing_ids = {rec["scene_id"] for rec in scenes}
            by_template: dict[str, int] = {
                rec["template_key"]: i
                for i, rec in enumerate(scenes)
                if rec.get("scene_kind") == "builtin" and not rec.get("deleted")
            }

            # Propagate default destination updates to non-overridden built-in scenes.
            new_default_dest = cfg.get("default_destination_device_id")
            if new_default_dest and new_default_dest != old_default_dest and default_speaker_obj is not None:
                for idx in by_template.values():
                    rec = scenes[idx]
                    if rec.get("destination_override"):
                        continue
                    old_sync = self._sync_tuple(rec)
                    rec["destination_device_id"] = new_default_dest
                    rec["room_hint"] = self._speaker_room(default_speaker_obj)
                    if self._sync_tuple(rec) != old_sync:
                        rec["updated_at"] = now
                        if rec.get("google_home_visible"):
                            rec["sync_status"] = "pending"
                            rec["last_sync_error"] = None

            for tkey, raw_patch in (templates or {}).items():
                if tkey not in BUILTIN_SCENE_TEMPLATES:
                    raise ValueError(f"Unknown built-in scene template: {tkey!r}")
                if not isinstance(raw_patch, dict):
                    raise ValueError(f"Template configuration for {tkey!r} must be an object")
                tpl = BUILTIN_SCENE_TEMPLATES[tkey]
                idx = by_template.get(tkey)

                if idx is None:
                    if not raw_patch.get("enabled", False):
                        continue
                    dest_override = bool(raw_patch.get("destination_device_id"))
                    dest_id = (
                        str(raw_patch["destination_device_id"]).strip()
                        if dest_override
                        else (cfg.get("default_destination_device_id") or "")
                    )
                    speaker = _validate_destination_speaker(speakers, dest_id)
                    raw_name = raw_patch.get("name") if raw_patch.get("name") is not None else tpl["default_name"]
                    clean_name = _validate_name(raw_name)
                    clean_nicks = _normalize_nicknames(clean_name, raw_patch.get("nicknames"))
                    merged_params = default_params_for_template(tkey)
                    if raw_patch.get("selection_params") is not None:
                        if not isinstance(raw_patch["selection_params"], dict):
                            raise ValueError("selection_params must be a dictionary")
                        merged_params.update(raw_patch["selection_params"])
                    sel_type, sel_params = _validate_selection(tpl["selection_type"], merged_params)
                    policy = (
                        raw_patch.get("safety_policy")
                        if raw_patch.get("safety_policy") is not None
                        else cfg["default_safety_policy"]
                    )
                    if policy not in SUPPORTED_SAFETY_POLICIES:
                        raise ValueError(f"Unsupported safety_policy: {policy!r}")
                    dry_run = (
                        bool(raw_patch["dry_run"])
                        if raw_patch.get("dry_run") is not None
                        else bool(cfg["default_dry_run"])
                    )
                    gh_visible = (
                        bool(raw_patch["google_home_visible"])
                        if raw_patch.get("google_home_visible") is not None
                        else True
                    )
                    room_val = raw_patch.get("room_hint")
                    resolved_room = (
                        room_val.strip()
                        if isinstance(room_val, str) and room_val.strip()
                        else self._speaker_room(speaker)
                    )
                    sid = new_scene_id()
                    while sid in existing_ids:
                        sid = new_scene_id()
                    existing_ids.add(sid)
                    record = {
                        "scene_id": sid,
                        "scene_kind": "builtin",
                        "template_key": tkey,
                        "destination_override": dest_override,
                        "name": clean_name,
                        "nicknames": clean_nicks,
                        "enabled": True,
                        "google_home_visible": gh_visible,
                        "destination_device_id": dest_id,
                        "room_hint": resolved_room,
                        "selection_type": sel_type,
                        "selection_params": sel_params,
                        "safety_policy": policy,
                        "dry_run": dry_run,
                        "created_at": now,
                        "updated_at": now,
                        "deleted": False,
                        "sync_status": "pending" if gh_visible else "not_exposed",
                        "last_sync_error": None,
                        "last_synced_fingerprint": None,
                    }
                    scenes.append(record)
                    by_template[tkey] = len(scenes) - 1
                else:
                    rec = scenes[idx]
                    rec_before = copy.deepcopy(rec)
                    sync_before = self._sync_tuple(rec)

                    new_name = (
                        _validate_name(raw_patch["name"])
                        if raw_patch.get("name") is not None
                        else rec["name"]
                    )
                    if "nicknames" in raw_patch and raw_patch["nicknames"] is not None:
                        new_nicks = _normalize_nicknames(new_name, raw_patch["nicknames"])
                    elif raw_patch.get("name") is not None:
                        kept = [
                            n
                            for n in rec.get("nicknames", [])
                            if _norm(n) != _norm(rec["name"])
                        ]
                        new_nicks = _normalize_nicknames(new_name, [new_name, *kept])
                    else:
                        new_nicks = _normalize_nicknames(new_name, rec.get("nicknames"))

                    clear_override = bool(raw_patch.get("use_default_destination")) or (
                        "destination_device_id" in raw_patch and raw_patch["destination_device_id"] is None
                    )
                    if clear_override:
                        new_dest = cfg.get("default_destination_device_id") or ""
                        dest_override = False
                    elif raw_patch.get("destination_device_id") is not None:
                        new_dest = str(raw_patch["destination_device_id"]).strip()
                        dest_override = True
                    else:
                        new_dest = rec["destination_device_id"]
                        dest_override = bool(rec.get("destination_override", False))

                    speaker = _validate_destination_speaker(speakers, new_dest)
                    dest_changed = new_dest != rec["destination_device_id"]

                    if "room_hint" in raw_patch:
                        room_val = raw_patch["room_hint"]
                        resolved_room = (
                            room_val.strip() if isinstance(room_val, str) and room_val.strip() else None
                        )
                    elif dest_changed:
                        resolved_room = self._speaker_room(speaker)
                    else:
                        resolved_room = rec.get("room_hint")

                    if raw_patch.get("selection_params") is not None:
                        if not isinstance(raw_patch["selection_params"], dict):
                            raise ValueError("selection_params must be a dictionary")
                        merged_params = dict(rec.get("selection_params") or {})
                        merged_params.update(raw_patch["selection_params"])
                        _, sel_params = _validate_selection(tpl["selection_type"], merged_params)
                    else:
                        sel_params = rec["selection_params"]

                    policy = rec.get("safety_policy", "idle_only")
                    if raw_patch.get("safety_policy") is not None:
                        policy = raw_patch["safety_policy"]
                        if policy not in SUPPORTED_SAFETY_POLICIES:
                            raise ValueError(f"Unsupported safety_policy: {policy!r}")

                    rec["name"] = new_name
                    rec["nicknames"] = new_nicks
                    rec["destination_device_id"] = new_dest
                    rec["destination_override"] = dest_override
                    rec["room_hint"] = resolved_room
                    rec["selection_params"] = sel_params
                    rec["safety_policy"] = policy
                    if raw_patch.get("enabled") is not None:
                        rec["enabled"] = bool(raw_patch["enabled"])
                    if raw_patch.get("google_home_visible") is not None:
                        rec["google_home_visible"] = bool(raw_patch["google_home_visible"])
                    if raw_patch.get("dry_run") is not None:
                        rec["dry_run"] = bool(raw_patch["dry_run"])

                    if rec != rec_before:
                        rec["updated_at"] = now
                    sync_after = self._sync_tuple(rec)
                    if not rec["google_home_visible"]:
                        rec["sync_status"] = "not_exposed"
                        rec["last_sync_error"] = None
                    elif sync_after != sync_before:
                        rec["sync_status"] = "pending"
                        rec["last_sync_error"] = None

            # Global built-in enablement toggle marks visible built-in scenes pending sync.
            if bool(cfg.get("enabled", False)) != global_enabled_before:
                for rec in scenes:
                    if (
                        rec.get("scene_kind") == "builtin"
                        and not rec.get("deleted")
                        and rec.get("google_home_visible")
                    ):
                        rec["sync_status"] = "pending"
                        rec["last_sync_error"] = None
                        rec["updated_at"] = now

            # Validate global uniqueness & sync cap atomically across ALL active scenes.
            for rec in scenes:
                if rec.get("deleted"):
                    continue
                self._check_name_conflicts(
                    scenes,
                    speakers,
                    list(rec.get("nicknames") or [rec["name"]]),
                    exclude_scene_id=rec["scene_id"],
                )
            self._check_sync_cap(scenes)

            data["builtin_config"] = cfg
            data["scenes"] = scenes
            changed = data != before_data
            if changed:
                self._save_unlocked(data)

            builtin_scenes = {
                rec["template_key"]: copy.deepcopy(rec)
                for rec in scenes
                if rec.get("scene_kind") == "builtin" and not rec.get("deleted")
            }
            ordered = [
                builtin_scenes[key] for key in BUILTIN_TEMPLATE_ORDER if key in builtin_scenes
            ]
            return {
                "builtin_config": copy.deepcopy(cfg),
                "scenes": ordered,
                "changed": changed,
            }

    def mark_sync_result(
        self,
        speakers: list[dict[str, Any]],
        *,
        status: str,
        error: str | None = None,
    ) -> None:
        """Record the latest cloud catalog sync outcome on exposed scenes."""
        if status not in {"succeeded", "failed"}:
            return
        with self._lock:
            if not self.path.exists():
                return
            data = self._load_unlocked()
            changed = False
            for rec in data["scenes"]:
                if rec.get("deleted") or not rec.get("google_home_visible"):
                    continue
                spk = find_by_google_home_id(speakers, rec.get("destination_device_id"))
                if spk is None or spk.get("removed") or not is_google_home_exposed(spk):
                    continue
                target_status = "synced" if status == "succeeded" else "failed"
                target_error = None if status == "succeeded" else error
                if (
                    rec.get("sync_status") != target_status
                    or rec.get("last_sync_error") != target_error
                ):
                    rec["sync_status"] = target_status
                    rec["last_sync_error"] = target_error
                    changed = True
            if changed:
                self._save_unlocked(data)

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
        with self._lock:
            data = self._load_unlocked()
        builtin_config = data["builtin_config"]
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
                "enabled": self._effective_enabled(rec, builtin_config),
            }
            for rec, spk in visible
        ]
        rows.sort(key=lambda item: item["id"])
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def build_sanitized_cloud_scenes(self, speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Project only public/opaque Google Home SYNC metadata; keep selection rules local."""
        with self._lock:
            data = self._load_unlocked()
        builtin_config = data["builtin_config"]
        return [
            {
                "id": rec["scene_id"],
                "name": rec["name"],
                "nicknames": list(rec.get("nicknames") or [rec["name"]]),
                "room_hint": rec.get("room_hint"),
                "destination_device_id": rec["destination_device_id"],
                "speaker_name": speaker_playback_target(spk),
                "enabled": self._effective_enabled(rec, builtin_config),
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


def _resolve_scene_tracks(
    plex: Any,
    scene: dict[str, Any],
    *,
    gemini_api_key: str | None = None,
) -> list[Any]:
    res = resolve_scene_selection(
        plex,
        scene.get("selection_type", ""),
        scene.get("selection_params") or {},
        gemini_api_key=gemini_api_key,
    )
    if not res.available:
        raise ValueError(res.reason or "Scene selection unavailable")
    return list(res.tracks)


def _parse_scene_receiver_response(result: _CallbackResult) -> dict[str, Any] | None:
    response = result.response
    if not result.success or not response or response.get("type") != "RECEIVER_STATUS":
        return None
    status = response.get("status")
    if not isinstance(status, dict):
        return None
    raw_apps = status.get("applications")
    if raw_apps is None:
        applications: list[dict[str, Any]] = []
    elif isinstance(raw_apps, list):
        applications = raw_apps
    else:
        return None
    if len(applications) > 1 or any(not isinstance(app, dict) for app in applications):
        return None

    standby = status.get("isStandBy")
    if standby is not None and not isinstance(standby, bool):
        return None

    if not applications:
        return {
            "app_id": None,
            "standby": standby,
            "is_idle_screen": True,
            "has_media_ns": False,
        }

    app = applications[0]
    app_id = app.get("appId")
    if app_id is not None and not isinstance(app_id, str):
        return None
    namespaces = app.get("namespaces") or []
    ns_names = {
        ns.get("name")
        for ns in namespaces
        if isinstance(ns, dict) and isinstance(ns.get("name"), str)
    }
    has_media_ns = MEDIA_NAMESPACE in ns_names
    is_backdrop_idle = (
        app_id == BACKDROP_APP_ID
        and app.get("isIdleScreen") is True
        and not has_media_ns
    )
    return {
        "app_id": app_id,
        "standby": standby,
        "is_idle_screen": is_backdrop_idle,
        "has_media_ns": has_media_ns,
    }


def _member_group_classification(group_state: Any, member_uuid: Any) -> str:
    """Use maintained Cast Group census; empty registry alone never means clear."""
    if group_state is None:
        return "unknown"
    try:
        return group_state.classify(member_uuid)
    except Exception:
        return "unknown"


def inspect_scene_cast_session(speaker, timeout: float = 4.0) -> CastSession:
    """Inspect Cast status for Voice Scenes, allowing hardware-verified Backdrop idle."""
    cast = getattr(speaker, "cast", None)
    socket_client = getattr(cast, "socket_client", None)
    if cast is None or socket_client is None or not getattr(socket_client, "is_connected", False):
        return CastSession("disconnected", False)

    deadline = time.monotonic() + max(0.0, timeout)
    receiver_result = _CallbackResult(threading.Event())
    try:
        socket_client.receiver_controller.update_status(callback_function=receiver_result.callback)
    except Exception as exc:
        log.info("Voice scene status request failed (%s)", type(exc).__name__)
        return CastSession("indeterminate", True)

    receiver_result.event.wait(max(0.0, deadline - time.monotonic()))
    if not getattr(socket_client, "is_connected", False):
        return CastSession("disconnected", False, receiver_result.event.is_set(), False)

    receiver = _parse_scene_receiver_response(receiver_result)
    if receiver is None:
        return CastSession("indeterminate", True, False, False)

    group_state = getattr(speaker, "cast_group_state", None)
    group_uuid = getattr(cast, "uuid", None)
    group_status = _member_group_classification(group_state, group_uuid)
    if group_status == "active":
        return CastSession(
            "other_media_active",
            True,
            True,
            False,
            receiver["app_id"],
            receiver["standby"],
        )
    if group_status != "clear":
        return CastSession(
            "indeterminate",
            True,
            True,
            False,
            receiver["app_id"],
            receiver["standby"],
        )

    queue = _queue_snapshot(speaker)
    if receiver["is_idle_screen"]:
        # Backdrop (E8C28D3C + isIdleScreen) means no active Cast media app; bridge queue
        # fields can lag after the Hub returns to ambient — do not treat that as occupied.
        if queue.pending_load_generation is not None:
            classification = "indeterminate"
        else:
            classification = "idle"
        return CastSession(
            classification=classification,
            connected=True,
            receiver_status_received=True,
            media_status_received=False,
            receiver_app_id=receiver["app_id"],
            receiver_is_standby=receiver["standby"],
            queue_generation=queue.generation,
        )

    namespaces = getattr(socket_client, "app_namespaces", ()) or ()
    media_controller = cast.media_controller
    if getattr(media_controller, "namespace", MEDIA_NAMESPACE) not in namespaces:
        classification = (
            "other_app_active"
            if receiver["app_id"] and receiver["standby"] is False
            else "indeterminate"
        )
        return CastSession(
            classification=classification,
            connected=True,
            receiver_status_received=True,
            media_status_received=False,
            receiver_app_id=receiver["app_id"],
            receiver_is_standby=receiver["standby"],
            queue_generation=queue.generation,
        )

    media_result = _CallbackResult(threading.Event())
    try:
        media_controller.update_status(callback_function=media_result.callback)
    except Exception:
        return CastSession("indeterminate", True, True, False)

    media_result.event.wait(max(0.0, deadline - time.monotonic()))
    if not getattr(socket_client, "is_connected", False):
        return CastSession("disconnected", False, True, media_result.event.is_set())

    media = _fresh_media_response(media_result)
    if media is None:
        return CastSession("indeterminate", True, True, False)

    session_id = media["session_id"]
    player_state = media["player_state"]
    owns_media = bool(
        session_id is not None
        and queue.current
        and queue.pending_load_generation is None
        and queue.active_media_session_id is not None
        and str(queue.active_media_session_id) == str(session_id)
        and queue.expected_content_id
        and media["content_id"] == queue.expected_content_id
    )
    if session_id is not None:
        if player_state == "PAUSED":
            classification = "plex_paused" if owns_media else "other_media_paused"
        elif player_state in {"PLAYING", "BUFFERING"}:
            classification = "plex_active" if owns_media else "other_media_active"
        else:
            classification = "indeterminate"
    elif queue.has_unresolved_queue_state:
        classification = "indeterminate"
    elif receiver["app_id"] and receiver["app_id"] != DEFAULT_MEDIA_RECEIVER_APP_ID:
        classification = "other_app_active" if receiver["standby"] is False else "indeterminate"
    elif receiver["app_id"] == DEFAULT_MEDIA_RECEIVER_APP_ID and receiver["standby"] is True:
        classification = "idle"
    else:
        classification = "indeterminate"
    return CastSession(
        classification=classification,
        connected=True,
        receiver_status_received=True,
        media_status_received=True,
        receiver_app_id=receiver["app_id"],
        receiver_is_standby=receiver["standby"],
        media_session_id=session_id,
        player_state=player_state,
        media_content_id=media["content_id"],
        queue_generation=queue.generation,
    )


def _verify_lock_session_state(
    speaker: Any,
    state: CastSession,
    queue: Any,
    initial_generation: int | None,
) -> str | None:
    """Verify under speaker.lock that no external session or takeover raced selection."""
    if queue.generation != initial_generation:
        return "queue_changed"

    media_status = getattr(getattr(speaker, "cast", None), "media_controller", None)
    media_status = getattr(media_status, "status", None)
    live_session_id = getattr(media_status, "media_session_id", None)
    live_player_state = str(getattr(media_status, "player_state", "UNKNOWN")).upper()
    live_content_id = getattr(media_status, "content_id", None)

    if state.classification == "idle":
        if queue.pending_load_generation is not None:
            return "queue_changed"
        if live_session_id is not None or live_player_state in {"PLAYING", "PAUSED", "BUFFERING"}:
            return "cast_state_changed"
    elif state.classification in {"plex_active", "plex_paused"}:
        if (
            not queue.current
            or queue.pending_load_generation is not None
            or queue.active_media_session_id is None
            or live_session_id is None
            or str(live_session_id) != str(queue.active_media_session_id)
            or str(live_session_id) != str(state.media_session_id)
            or not queue.expected_content_id
            or live_content_id != queue.expected_content_id
            or live_player_state not in {"PLAYING", "PAUSED", "BUFFERING"}
        ):
            return "cast_state_changed"
    else:
        return "cast_state_changed"

    receiver_status = getattr(speaker.cast, "status", None)
    if getattr(receiver_status, "app_id", None) != state.receiver_app_id:
        return "cast_state_changed"
    if (
        state.receiver_is_standby is not None
        and getattr(receiver_status, "is_stand_by", None) is not None
        and getattr(receiver_status, "is_stand_by", None) != state.receiver_is_standby
    ):
        return "cast_state_changed"
    group_state = getattr(speaker, "cast_group_state", None)
    if group_state is not None:
        group_classification = _member_group_classification(
            group_state,
            getattr(speaker.cast, "uuid", None),
        )
        if group_classification != "clear":
            return f"group_{group_classification}"
    return None


class VoiceSceneExecutor:
    """Resolves Voice Scene activations locally with safety-policy, group, and dedupe guards."""

    def __init__(
        self,
        *,
        cast: Any,
        plex_provider: Callable[[], Any],
        registry: VoiceSceneRegistry | None = None,
        speakers_provider: Callable[[], list[dict[str, Any]]] | None = None,
        gemini_api_key_provider: Callable[[], str] | None = None,
        inspector=inspect_scene_cast_session,
        message_deduper: PubSubMessageDeduper | None = None,
        duplicate_window: float = 20.0,
        force_dry_run: bool = False,
    ):
        self.registry = registry or VoiceSceneRegistry()
        self.speakers_provider = speakers_provider or catalog_store.list_speaker_records
        self.cast = cast
        self.plex_provider = plex_provider
        self.gemini_api_key_provider = gemini_api_key_provider
        self.inspector = inspector
        self.message_deduper = message_deduper or PubSubMessageDeduper()
        self.duplicate_window = duplicate_window
        self.force_dry_run = bool(force_dry_run)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._started: dict[str, float] = {}
        self._last_scene: dict[str, str] = {}

    def _gemini_api_key(self) -> str:
        if self.gemini_api_key_provider is None:
            return ""
        try:
            return str(self.gemini_api_key_provider() or "").strip()
        except Exception:
            return ""

    @staticmethod
    def _format_preview_tracks(tracks: list[Any]) -> list[dict[str, Any]]:
        return [
            {
                "title": getattr(t, "title", ""),
                "artist": getattr(t, "grandparentTitle", ""),
                "album": getattr(t, "parentTitle", ""),
            }
            for t in tracks[:10]
        ]

    def test_selection(self, scene_id: str) -> dict[str, Any]:
        """Resolve a scene's tracks for preview without touching Cast."""
        scene = self.registry.get_scene(scene_id, include_deleted=False)
        if scene is None:
            raise KeyError(scene_id)
        plex = self.plex_provider()
        if plex is None:
            raise ValueError("Plex is not connected")
        res = resolve_scene_selection(
            plex,
            scene["selection_type"],
            scene.get("selection_params") or {},
            gemini_api_key=self._gemini_api_key(),
        )
        available = bool(res.available and res.tracks)
        return {
            "scene_id": scene_id,
            "name": scene["name"],
            "selection_type": scene["selection_type"],
            "dry_run": bool(self.force_dry_run or scene.get("dry_run", True)),
            "available": available,
            "status": "available" if available else "unavailable",
            "reason": None if available else (res.reason or "Scene selection returned no tracks"),
            "source": res.source,
            "selection_detail": res.detail,
            "track_count": len(res.tracks),
            "tracks": self._format_preview_tracks(res.tracks),
        }

    def test_template(
        self,
        template_key: str,
        selection_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a built-in template's tracks in dry-run mode without touching Cast."""
        tpl = BUILTIN_SCENE_TEMPLATES.get(template_key)
        if tpl is None:
            raise KeyError(template_key)
        merged_params = default_params_for_template(template_key)
        if selection_params is not None:
            if not isinstance(selection_params, dict):
                raise ValueError("selection_params must be a dictionary")
            merged_params.update(selection_params)
        sel_type, params = validate_scene_selection(tpl["selection_type"], merged_params)
        plex = self.plex_provider()
        if plex is None:
            raise ValueError("Plex is not connected")
        res = resolve_scene_selection(
            plex,
            sel_type,
            params,
            gemini_api_key=self._gemini_api_key(),
        )
        available = bool(res.available and res.tracks)
        return {
            "template_key": template_key,
            "name": tpl["default_name"],
            "selection_type": sel_type,
            "selection_params": params,
            "dry_run": True,
            "available": available,
            "status": "available" if available else "unavailable",
            "reason": None if available else (res.reason or "Template selection returned no tracks"),
            "source": res.source,
            "selection_detail": res.detail,
            "track_count": len(res.tracks),
            "tracks": self._format_preview_tracks(res.tracks),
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
        if (
            scene.get("scene_kind") == "builtin"
            and not self.registry.get_builtin_config().get("enabled", False)
        ):
            return {"status": "builtin_scenes_disabled", "scene_id": scene_id}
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

        safety_policy = scene.get("safety_policy") or "idle_only"
        if safety_policy not in SUPPORTED_SAFETY_POLICIES:
            return {"status": "invalid_safety_policy", "scene_id": scene_id, "device_id": device_id}
        allowed_states = (
            {"idle"} if safety_policy == "idle_only" else {"idle", "plex_active", "plex_paused"}
        )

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
            if (
                not dry_run
                and state.classification in {"plex_active", "plex_paused"}
                and getattr(speaker, "active_voice_scene_id", None) == scene_id
            ):
                activity.record("Google Home", "voice scene already playing", speaker_label)
                return {
                    "status": "already_playing",
                    "scene_id": scene_id,
                    "device_id": device_id,
                }
            if state.classification not in allowed_states:
                activity.record("Google Home", f"voice scene skipped: {state.classification}", speaker_label)
                return {
                    "status": f"skipped_{state.classification}",
                    "scene_id": scene_id,
                    "device_id": device_id,
                }

            if (
                not dry_run
                and time.monotonic() - self._started.get(device_id, 0) < self.duplicate_window
                and self._last_scene.get(device_id) == scene_id
            ):
                return {"status": "duplicate_suppressed", "scene_id": scene_id, "device_id": device_id}

            plex = self.plex_provider()
            if plex is None:
                return {"status": "plex_unavailable", "scene_id": scene_id, "device_id": device_id}
            initial_generation = state.queue_generation

            try:
                selection = resolve_scene_selection(
                    plex,
                    scene["selection_type"],
                    scene.get("selection_params") or {},
                    gemini_api_key=self._gemini_api_key(),
                )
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
            if not selection.available:
                return {
                    "status": "selection_unavailable",
                    "scene_id": scene_id,
                    "device_id": device_id,
                    "reason": selection.reason,
                }
            tracks = list(selection.tracks)
            if not tracks:
                return {"status": "selection_empty", "scene_id": scene_id, "device_id": device_id}

            state = self.inspector(speaker)
            if state.classification not in allowed_states:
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
                lock_error = _verify_lock_session_state(speaker, state, queue, initial_generation)
                if lock_error is not None:
                    return {"status": lock_error, "scene_id": scene_id, "device_id": device_id}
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
                self._last_scene[device_id] = scene_id
                speaker.active_voice_scene_id = scene_id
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
