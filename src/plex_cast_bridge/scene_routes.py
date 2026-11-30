"""Local API routes for managing dynamic Google Home Voice Scenes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from . import catalog_store, catalog_sync
from .playback_routes import _require_plex
from .scene_templates import (
    BUILTIN_SCENE_TEMPLATES,
    BUILTIN_TEMPLATE_ORDER,
    check_template_availability,
)
from .voice_scenes import (
    _UNSET,
    DEFAULT_MAX_SYNCED_SCENES,
    VoiceSceneExecutor,
    VoiceSceneRegistry,
)

router = APIRouter(prefix="/api/scenes")

SelectionType = Literal[
    "library_shuffle",
    "album_radio",
    "surprise_me",
    "discovery",
    "new_music",
    "favorites",
    "classics",
    "deep_cuts",
    "chill",
    "smart_dj",
    "preferred_artist",
]
SafetyPolicyType = Literal["idle_only", "idle_or_plex_owned"]


class SceneCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    nicknames: list[str] | None = None
    destination_device_id: str = Field(min_length=1)
    room_hint: str | None = Field(default=None, max_length=80)
    selection_type: SelectionType
    selection_params: dict[str, Any] = Field(default_factory=dict)
    enabled: StrictBool = True
    google_home_visible: StrictBool = True
    safety_policy: SafetyPolicyType = "idle_only"
    dry_run: StrictBool = True


class ScenePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    nicknames: list[str] | None = None
    destination_device_id: str | None = Field(default=None, min_length=1)
    room_hint: str | None = Field(default=None, max_length=80)
    selection_type: SelectionType | None = None
    selection_params: dict[str, Any] | None = None
    enabled: StrictBool | None = None
    google_home_visible: StrictBool | None = None
    safety_policy: SafetyPolicyType | None = None
    dry_run: StrictBool | None = None


class BuiltinTemplatePatch(BaseModel):
    enabled: StrictBool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    nicknames: list[str] | None = None
    destination_device_id: str | None = Field(default=None, min_length=1)
    use_default_destination: StrictBool | None = None
    room_hint: str | None = Field(default=None, max_length=80)
    selection_params: dict[str, Any] | None = None
    safety_policy: SafetyPolicyType | None = None
    google_home_visible: StrictBool | None = None
    dry_run: StrictBool | None = None


class BuiltinTemplatesBulkRequest(BaseModel):
    enabled: StrictBool | None = None
    default_destination_device_id: str | None = Field(default=None, min_length=1)
    default_safety_policy: SafetyPolicyType | None = None
    default_dry_run: StrictBool | None = None
    templates: dict[str, BuiltinTemplatePatch] = Field(default_factory=dict)


class TemplateTestRequest(BaseModel):
    selection_params: dict[str, Any] | None = None


def _sync_after_scene_mutation() -> dict[str, Any]:
    return catalog_store.schedule_google_home_sync()


def _gemini_api_key_from_state(state: Any) -> str:
    settings = getattr(state, "settings", None)
    secret = getattr(settings, "gemini_api_key", None)
    if secret is None:
        return ""
    if hasattr(secret, "get_secret_value"):
        return str(secret.get_secret_value() or "").strip()
    return str(secret or "").strip()


def _build_templates_payload(
    registry: VoiceSceneRegistry,
    plex: Any,
    gemini_api_key: str,
) -> dict[str, Any]:
    builtin_config = registry.get_builtin_config()
    builtin_scenes = {
        rec["template_key"]: rec
        for rec in registry.list_scenes(kind="builtin")
        if rec.get("template_key")
    }
    global_enabled = bool(builtin_config.get("enabled", False))
    items: list[dict[str, Any]] = []
    for key in BUILTIN_TEMPLATE_ORDER:
        tpl = BUILTIN_SCENE_TEMPLATES[key]
        scene = builtin_scenes.get(key)
        params = scene.get("selection_params") if scene else tpl["default_params"]
        avail = check_template_availability(
            plex,
            key,
            params,
            gemini_api_key=gemini_api_key,
        )
        effective_enabled = bool(
            global_enabled and scene is not None and scene.get("enabled", True)
        )
        items.append(
            {
                "template_key": key,
                "default_name": tpl["default_name"],
                "selection_type": tpl["selection_type"],
                "default_params": dict(tpl["default_params"]),
                "priority": tpl["priority"],
                "uses_optional_music_index": tpl["uses_optional_music_index"],
                "requires_gemini": tpl["requires_gemini"],
                "description": tpl["description"],
                "configured": scene is not None,
                "effective_enabled": effective_enabled,
                "availability": {
                    "available": avail.available,
                    "status": avail.status,
                    "reason": avail.reason,
                    "source": avail.source,
                    "details": avail.details,
                },
                "scene": scene,
            }
        )
    return {
        "builtin_config": builtin_config,
        "templates": items,
        "max_synced_scenes": DEFAULT_MAX_SYNCED_SCENES,
        "google_home_sync": catalog_sync.public_sync_status(),
    }


@router.get("")
async def list_scenes_endpoint(kind: Literal["builtin", "custom"] | None = Query(default=None)):
    def read():
        registry = VoiceSceneRegistry()
        return {
            "scenes": registry.list_scenes(kind=kind),
            "builtin_config": registry.get_builtin_config(),
            "max_synced_scenes": DEFAULT_MAX_SYNCED_SCENES,
            "google_home_sync": catalog_sync.public_sync_status(),
        }

    return await run_in_threadpool(read)


@router.get("/templates")
async def list_scene_templates_endpoint(request: Request):
    state = request.app.state
    plex = getattr(state, "plex", None)
    gemini_key = _gemini_api_key_from_state(state)

    def read():
        registry = VoiceSceneRegistry()
        return _build_templates_payload(registry, plex, gemini_key)

    return await run_in_threadpool(read)


@router.put("/templates")
async def configure_scene_templates_endpoint(body: BuiltinTemplatesBulkRequest, request: Request):
    state = request.app.state
    plex = getattr(state, "plex", None)
    gemini_key = _gemini_api_key_from_state(state)

    def configure():
        registry = VoiceSceneRegistry()
        speakers = catalog_store.list_speaker_records()
        default_dest = (
            body.default_destination_device_id
            if "default_destination_device_id" in body.model_fields_set
            else _UNSET
        )
        template_patches = {
            tkey: patch.model_dump(exclude_unset=True)
            for tkey, patch in body.templates.items()
        }
        result = registry.configure_builtin_templates(
            speakers=speakers,
            enabled=body.enabled,
            default_destination_device_id=default_dest,
            default_safety_policy=body.default_safety_policy,
            default_dry_run=body.default_dry_run,
            templates=template_patches,
        )
        sync_info = _sync_after_scene_mutation()
        payload = _build_templates_payload(registry, plex, gemini_key)
        payload["changed"] = result["changed"]
        payload["sync"] = sync_info
        return payload

    try:
        return await run_in_threadpool(configure)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/templates/{template_key}/test")
async def test_scene_template_endpoint(
    template_key: str,
    request: Request,
    body: TemplateTestRequest | None = None,
):
    plex = _require_plex(request)
    state = request.app.state

    def run_preview():
        executor = VoiceSceneExecutor(
            cast=state.cast,
            plex_provider=lambda: plex,
            gemini_api_key_provider=lambda: _gemini_api_key_from_state(state),
            force_dry_run=True,
        )
        return executor.test_template(
            template_key,
            body.selection_params if body is not None else None,
        )

    try:
        return await run_in_threadpool(run_preview)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Template not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
            safety_policy=body.safety_policy,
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
            safety_policy=body.safety_policy,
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
            gemini_api_key_provider=lambda: _gemini_api_key_from_state(state),
            force_dry_run=True,
        )
        return executor.test_selection(scene_id)

    try:
        return await run_in_threadpool(run_preview)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Scene not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
