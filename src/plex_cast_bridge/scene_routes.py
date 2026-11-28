"""Local API routes for managing dynamic Google Home Voice Scenes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from . import catalog_store, catalog_sync
from .playback_routes import _require_plex
from .voice_scenes import (
    DEFAULT_MAX_SYNCED_SCENES,
    VoiceSceneExecutor,
    VoiceSceneRegistry,
)

router = APIRouter(prefix="/api/scenes")


class SceneCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    nicknames: list[str] | None = None
    destination_device_id: str = Field(min_length=1)
    room_hint: str | None = Field(default=None, max_length=80)
    selection_type: Literal["library_shuffle", "preferred_artist"]
    selection_params: dict[str, Any] = Field(default_factory=dict)
    enabled: StrictBool = True
    google_home_visible: StrictBool = True
    dry_run: StrictBool = True


class ScenePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    nicknames: list[str] | None = None
    destination_device_id: str | None = Field(default=None, min_length=1)
    room_hint: str | None = Field(default=None, max_length=80)
    selection_type: Literal["library_shuffle", "preferred_artist"] | None = None
    selection_params: dict[str, Any] | None = None
    enabled: StrictBool | None = None
    google_home_visible: StrictBool | None = None
    dry_run: StrictBool | None = None


def _sync_after_scene_mutation() -> dict[str, Any]:
    return catalog_store.schedule_google_home_sync()


@router.get("")
async def list_scenes_endpoint():
    def read():
        registry = VoiceSceneRegistry()
        return {
            "scenes": registry.list_scenes(),
            "max_synced_scenes": DEFAULT_MAX_SYNCED_SCENES,
            "google_home_sync": catalog_sync.public_sync_status(),
        }

    return await run_in_threadpool(read)


@router.post("", status_code=201)
async def create_scene_endpoint(body: SceneCreate):
    def create():
        registry = VoiceSceneRegistry()
        speakers = catalog_store.list_speaker_records()
        scene = registry.create_scene(
            name=body.name,
            nicknames=body.nicknames,
            destination_device_id=body.destination_device_id,
            room_hint=body.room_hint,
            selection_type=body.selection_type,
            selection_params=body.selection_params,
            speakers=speakers,
            enabled=bool(body.enabled),
            google_home_visible=bool(body.google_home_visible),
            dry_run=bool(body.dry_run),
        )
        sync_info = _sync_after_scene_mutation()
        return {"scene": scene, "sync": sync_info}

    try:
        return await run_in_threadpool(create)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{scene_id}")
async def update_scene_endpoint(scene_id: str, body: ScenePatch):
    def update():
        registry = VoiceSceneRegistry()
        speakers = catalog_store.list_speaker_records()
        scene = registry.update_scene(
            scene_id,
            speakers=speakers,
            name=body.name,
            nicknames=body.nicknames,
            destination_device_id=body.destination_device_id,
            room_hint=body.room_hint,
            selection_type=body.selection_type,
            selection_params=body.selection_params,
            enabled=body.enabled,
            google_home_visible=body.google_home_visible,
            dry_run=body.dry_run,
        )
        sync_info = _sync_after_scene_mutation()
        return {"scene": scene, "sync": sync_info}

    try:
        return await run_in_threadpool(update)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Scene not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{scene_id}")
async def delete_scene_endpoint(scene_id: str):
    def delete():
        registry = VoiceSceneRegistry()
        scene = registry.delete_scene(scene_id)
        sync_info = _sync_after_scene_mutation()
        return {"scene": scene, "sync": sync_info}

    try:
        return await run_in_threadpool(delete)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Scene not found") from exc


@router.post("/{scene_id}/test")
async def test_scene_endpoint(scene_id: str, request: Request):
    plex = _require_plex(request)
    state = request.app.state

    def run_preview():
        executor = VoiceSceneExecutor(
            cast=state.cast,
            plex_provider=lambda: plex,
            force_dry_run=True,
        )
        return executor.test_selection(scene_id)

    try:
        return await run_in_threadpool(run_preview)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Scene not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
