"""Debounced Google Home synchronization coordinator for dynamic Voice Scenes."""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from plex_cast_bridge.speaker_registry import google_home_sync_fingerprint

from .registry import VoiceSceneRegistry, sanitize_cloud_catalog_with_scenes

log = logging.getLogger(__name__)


class VoiceSceneSyncCoordinator:
    """Reuses catalog versioning, debouncing, and Request Sync semantics without modifying prod."""

    def __init__(
        self,
        *,
        registry: VoiceSceneRegistry,
        speakers_provider: Callable[[], list[dict[str, Any]]],
        base_catalog_provider: Callable[[], dict[str, Any]],
        upload_fn: Callable[[int, dict[str, Any], bool], dict[str, Any]],
        state_path: Path,
        debounce_sec: float = 2.0,
    ):
        self.registry = registry
        self.speakers_provider = speakers_provider
        self.base_catalog_provider = base_catalog_provider
        self.upload_fn = upload_fn
        self.state_path = Path(state_path)
        self.debounce_sec = max(0.0, float(debounce_sec))
        self._state_lock = threading.RLock()
        self._push_lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._closed = False

    def load_state(self) -> dict[str, Any]:
        with self._state_lock:
            if not self.state_path.exists():
                return {
                    "version": 0,
                    "last_combined_fingerprint": None,
                    "last_push_status": "idle",
                    "last_catalog_upload": "idle",
                    "last_request_sync": None,
                    "last_error": None,
                    "retry_attempt": 0,
                }
            return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _save_state(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._state_lock:
            data = self.load_state()
            data.update(patch)
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.state_path)
            try:
                self.state_path.chmod(0o600)
            except OSError:
                pass
            return data

    def combined_fingerprint(self) -> str:
        speakers = self.speakers_provider()
        speaker_fp = google_home_sync_fingerprint(speakers)
        scene_fp = self.registry.sync_fingerprint(speakers)
        return f"{speaker_fp}::{scene_fp}"

    def notify_change(self, *, reason: str = "scene_change") -> dict[str, Any]:
        """Debounce catalog upload + Request Sync only when SYNC-relevant metadata changed."""
        with self._state_lock:
            if self._closed:
                return {"status": "closed", "sync_scheduled": False}
            fingerprint = self.combined_fingerprint()
            state = self.load_state()
            if (
                state.get("last_combined_fingerprint") == fingerprint
                and state.get("last_push_status") in {"succeeded", "pending", "configured"}
            ):
                return {"status": "unchanged", "sync_scheduled": False, "reason": reason}

            next_version = int(state.get("version") or 0) + 1
            self._save_state(
                {
                    "version": next_version,
                    "last_combined_fingerprint": fingerprint,
                    "last_push_status": "pending",
                    "last_catalog_upload": "pending",
                    "last_error": None,
                }
            )
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce_sec, self._run_debounced)
            self._timer.daemon = True
            self._timer.start()
            return {
                "status": "pending",
                "version": next_version,
                "sync_scheduled": True,
                "reason": reason,
            }

    def _run_debounced(self) -> None:
        self.flush_now(force_sync=True)

    def flush_now(self, *, force_sync: bool = True) -> dict[str, Any]:
        with self._push_lock:
            with self._state_lock:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                state = self.load_state()
                speakers = copy.deepcopy(self.speakers_provider())
                base_catalog = copy.deepcopy(self.base_catalog_provider())
                fingerprint = (
                    f"{google_home_sync_fingerprint(speakers)}::{self.registry.sync_fingerprint(speakers)}"
                )
                sanitized_catalog = sanitize_cloud_catalog_with_scenes(
                    base_catalog, speakers, self.registry
                )
                version = int(state.get("version") or 0) + 1
                self._save_state(
                    {
                        "version": version,
                        "last_combined_fingerprint": fingerprint,
                        "last_push_status": "pending",
                        "last_catalog_upload": "pending",
                    }
                )

            try:
                payload = self.upload_fn(version, sanitized_catalog, force_sync)
            except Exception as exc:
                attempt = int(self.load_state().get("retry_attempt") or 0) + 1
                err_msg = f"{type(exc).__name__}: {exc}"
                self.registry.mark_sync_result(status="failed", error=err_msg)
                return self._save_state(
                    {
                        "last_push_status": "failed",
                        "last_catalog_upload": "failed",
                        "last_error": err_msg,
                        "retry_attempt": attempt,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    }
                )

            req_sync = payload.get("request_sync") or {}
            sync_state = req_sync.get("state")
            upload_ok = bool(payload.get("meta"))
            if not upload_ok or sync_state == "failed":
                overall = "failed"
                scene_status = "failed"
            elif sync_state == "pending":
                overall = "pending"
                scene_status = "pending"
            elif force_sync and sync_state not in {"succeeded", "accepted", "skipped"}:
                overall = "pending"
                scene_status = "pending"
            else:
                overall = "succeeded"
                scene_status = "pending" if sync_state == "skipped" else "synced"

            err_detail = (
                None
                if sync_state in {None, "succeeded", "accepted", "pending", "skipped"}
                else req_sync.get("detail")
            )
            self.registry.mark_sync_result(
                status=scene_status,
                fingerprint=fingerprint if scene_status == "synced" else None,
                error=err_detail,
            )
            attempt = int(self.load_state().get("retry_attempt") or 0) + 1 if overall == "failed" else 0
            return self._save_state(
                {
                    "last_push_status": overall,
                    "last_catalog_upload": "succeeded" if upload_ok else "failed",
                    "last_request_sync": req_sync,
                    "last_cloud_meta": payload.get("meta"),
                    "last_error": err_detail,
                    "retry_attempt": attempt,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
            )

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
