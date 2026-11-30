"""Safe local Voice Scene executor reusing Voice Cold Start protections."""

from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Callable

from plex_cast_bridge.speaker_registry import find_by_google_home_id, is_cast_group
from plex_cast_bridge.voice_cold_start import (
    PubSubMessageDeduper,
    _queue_snapshot,
    inspect_cast_session,
)

from .registry import SCENE_ID_PREFIX, VoiceSceneRegistry

log = logging.getLogger(__name__)
_FORBIDDEN_SCENE_PAYLOAD_KEYS = {"query", "volume", "relative_volume", "mute"}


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
        registry: VoiceSceneRegistry,
        speakers_provider: Callable[[], list[dict[str, Any]]],
        cast: Any,
        plex_provider: Callable[[], Any],
        inspector=inspect_cast_session,
        message_deduper: PubSubMessageDeduper | None = None,
        duplicate_window: float = 20.0,
        dry_run: bool = True,
    ):
        self.registry = registry
        self.speakers_provider = speakers_provider
        self.cast = cast
        self.plex_provider = plex_provider
        self.inspector = inspector
        self.message_deduper = message_deduper or PubSubMessageDeduper()
        self.duplicate_window = duplicate_window
        self.dry_run = bool(dry_run)
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._started: dict[str, float] = {}

    def execute_pubsub_message(
        self,
        payload: Any,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            msg = validate_scene_pubsub_message(payload)
        except ValueError:
            log.warning("Rejected malformed activate_scene payload")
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

        with self._guard:
            lock = self._locks.setdefault(device_id, threading.Lock())

        with lock:
            if message_id and self.message_deduper.is_reserved(message_id):
                return {"status": "duplicate_suppressed", "scene_id": scene_id, "device_id": device_id}

            speaker = self.cast.get_device(device_id)
            expected_uuid = str(record.get("cast_uuid") or "").strip().lower()
            actual_uuid = str(getattr(getattr(speaker, "cast", None), "uuid", "") or "").strip().lower()
            if expected_uuid and actual_uuid != expected_uuid:
                return {"status": "cast_uuid_mismatch", "scene_id": scene_id, "device_id": device_id}

            state = self.inspector(speaker)
            if state.classification != "idle":
                return {
                    "status": f"skipped_{state.classification}",
                    "scene_id": scene_id,
                    "device_id": device_id,
                }

            if (
                not self.dry_run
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

                if self.dry_run:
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
                    return {"status": "failed", "scene_id": scene_id, "device_id": device_id}

            log.info(
                "Voice scene initiated scene_id=%s device_id=%s track_count=%d",
                scene_id,
                device_id,
                len(tracks),
            )
            return {
                "status": "initiated",
                "scene_id": scene_id,
                "device_id": device_id,
                "track_count": len(tracks),
            }
