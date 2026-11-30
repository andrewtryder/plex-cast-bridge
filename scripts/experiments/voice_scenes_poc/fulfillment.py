"""Experimental Google Home SCENE Cloud-to-cloud fulfillment wrapper."""

from __future__ import annotations

import logging
from typing import Any

from cloud_gateway import smart_home
from cloud_gateway.config import Settings
from cloud_gateway.pubsub_service import PubSubService

from .registry import DEFAULT_MAX_SYNCED_SCENES, SCENE_ID_PREFIX

log = logging.getLogger(__name__)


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
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    dest_id = str(scene.get("destination_device_id") or "").strip()
    if not dest_id:
        return None, "deviceNotFound", None
    spk = smart_home.find_speaker_record(catalog_data, dest_id)
    target, route_error = smart_home.resolve_execute_speaker(
        catalog_data,
        dest_id,
        default_speaker,
    )
    if route_error:
        return None, route_error, spk
    if not target:
        return None, "deviceNotFound", spk
    return target, None, spk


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
        spk = smart_home.find_speaker_record(catalog_data, dest_id)
        if spk is None or spk.get("removed") or not smart_home._speaker_is_exposed(spk):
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
    if (
        scene is None
        or scene.get("deleted")
        or not scene.get("google_home_visible", False)
    ):
        return {"status": "ERROR", "errorCode": "deviceNotFound"}
    dest_id = str(scene.get("destination_device_id") or "").strip()
    spk = smart_home.find_speaker_record(catalog_data, dest_id)
    if spk is None or spk.get("removed") or not smart_home._speaker_is_exposed(spk):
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


async def handle_experimental_smart_home_request(
    body: dict[str, Any],
    settings: Settings,
    pubsub_service: PubSubService,
    catalog_store: Any | None = None,
    refresh_token_store: Any | None = None,
    *,
    max_synced_scenes: int = DEFAULT_MAX_SYNCED_SCENES,
) -> dict[str, Any]:
    """Handle Smart Home intents with experimental SCENE support and unchanged SPEAKER behavior."""
    inputs = body.get("inputs", [])
    if not inputs:
        return await smart_home.handle_smart_home_request(
            body,
            settings,
            pubsub_service,
            catalog_store=catalog_store,
            refresh_token_store=refresh_token_store,
        )

    request_id = body.get("requestId", "")
    intent = inputs[0].get("intent")

    if intent == "action.devices.SYNC":
        base_resp = await smart_home.handle_smart_home_request(
            body,
            settings,
            pubsub_service,
            catalog_store=catalog_store,
            refresh_token_store=refresh_token_store,
        )
        catalog_data = smart_home._resolve_catalog(settings, catalog_store)
        scene_devices = build_scene_sync_devices(
            catalog_data,
            max_synced_scenes=max_synced_scenes,
        )
        devices = [
            dev
            for dev in (base_resp.get("payload", {}).get("devices") or [])
            if dev.get("type") != "action.devices.types.SCENE"
        ]
        devices.extend(scene_devices)
        base_resp["payload"]["devices"] = devices
        return base_resp

    if intent == "action.devices.QUERY":
        catalog_data = smart_home._resolve_catalog(settings, catalog_store)
        by_id, duplicates = _scene_records_index(catalog_data)
        query_devices = inputs[0].get("payload", {}).get("devices", [])
        requested_ids = [d.get("id") for d in query_devices if isinstance(d, dict) and d.get("id")]
        scene_ids = [dev_id for dev_id in requested_ids if str(dev_id).startswith(SCENE_ID_PREFIX)]
        speaker_ids = [dev_id for dev_id in requested_ids if not str(dev_id).startswith(SCENE_ID_PREFIX)]

        device_states: dict[str, Any] = {}
        if not requested_ids or speaker_ids:
            speaker_body = {
                "requestId": request_id,
                "inputs": [
                    {
                        "intent": "action.devices.QUERY",
                        "payload": {"devices": [{"id": dev_id} for dev_id in speaker_ids]},
                    }
                ],
            }
            speaker_resp = await smart_home.handle_smart_home_request(
                speaker_body,
                settings,
                pubsub_service,
                catalog_store=catalog_store,
                refresh_token_store=refresh_token_store,
            )
            device_states.update(speaker_resp.get("payload", {}).get("devices") or {})

        if not requested_ids:
            for dev in build_scene_sync_devices(catalog_data, max_synced_scenes=max_synced_scenes):
                device_states[dev["id"]] = _query_scene_state(
                    catalog_data, dev["id"], by_id, duplicates
                )
        else:
            for sid in scene_ids:
                device_states[sid] = _query_scene_state(catalog_data, sid, by_id, duplicates)

        return {"requestId": request_id, "payload": {"devices": device_states}}

    if intent == "action.devices.EXECUTE":
        catalog_data = smart_home._resolve_catalog(settings, catalog_store)
        by_id, duplicates = _scene_records_index(catalog_data)
        commands_input = inputs[0].get("payload", {}).get("commands", [])
        response_commands: list[dict[str, Any]] = []
        scene_success_ids: list[str] = []

        for cmd_entry in commands_input:
            if not isinstance(cmd_entry, dict):
                response_commands.append({"ids": [], "status": "ERROR", "errorCode": "hardError"})
                continue
            devices = cmd_entry.get("devices") or []
            executions = cmd_entry.get("execution")
            target_dev_ids = [
                d.get("id") for d in devices if isinstance(d, dict) and isinstance(d.get("id"), str) and d.get("id")
            ]
            if not target_dev_ids:
                response_commands.append({"ids": [], "status": "ERROR", "errorCode": "deviceNotFound"})
                continue

            speaker_devices = [d for d in devices if isinstance(d, dict) and not str(d.get("id") or "").startswith(SCENE_ID_PREFIX)]
            scene_dev_ids = [
                str(d.get("id")) for d in devices if isinstance(d, dict) and str(d.get("id") or "").startswith(SCENE_ID_PREFIX)
            ]

            if speaker_devices:
                sub_body = {
                    "requestId": request_id,
                    "inputs": [
                        {
                            "intent": "action.devices.EXECUTE",
                            "payload": {"commands": [{"devices": speaker_devices, "execution": executions}]},
                        }
                    ],
                }
                sub_resp = await smart_home.handle_smart_home_request(
                    sub_body,
                    settings,
                    pubsub_service,
                    catalog_store=catalog_store,
                    refresh_token_store=refresh_token_store,
                )
                response_commands.extend(sub_resp.get("payload", {}).get("commands") or [])

            for sid in scene_dev_ids:
                if sid in duplicates:
                    response_commands.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
                    continue
                scene = by_id.get(sid)
                if scene is None or scene.get("deleted") or not scene.get("google_home_visible", False):
                    response_commands.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
                    continue
                target_speaker, route_error, _spk = _resolve_scene_destination(
                    catalog_data,
                    scene,
                    settings.default_speaker_name,
                )
                if route_error == "deviceNotFound":
                    response_commands.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceNotFound"})
                    continue
                if not scene.get("enabled", True):
                    response_commands.append({"ids": [sid], "status": "ERROR", "errorCode": "deviceTurnedOff"})
                    continue
                if route_error or not target_speaker:
                    response_commands.append(
                        {"ids": [sid], "status": "ERROR", "errorCode": route_error or "deviceNotFound"}
                    )
                    continue

                exec_error = _validate_scene_executions(executions)
                if exec_error is not None:
                    response_commands.append({"ids": [sid], "status": "ERROR", "errorCode": exec_error})
                    continue

                dest_id = str(scene["destination_device_id"]).strip()
                published_ok = True
                for _exec_item in executions:
                    pubsub_payload = {
                        "action": "activate_scene",
                        "scene_id": sid,
                        "device_id": dest_id,
                        "speaker": target_speaker,
                    }
                    try:
                        await pubsub_service.publish(pubsub_payload)
                    except Exception as exc:
                        log.error(
                            "Failed to publish activate_scene for scene '%s' (error_type=%s)",
                            sid,
                            type(exc).__name__,
                        )
                        published_ok = False
                        break

                if published_ok:
                    if sid not in scene_success_ids:
                        scene_success_ids.append(sid)
                else:
                    response_commands.append(
                        {"ids": [sid], "status": "ERROR", "errorCode": "transientError"}
                    )

        if scene_success_ids:
            response_commands.insert(0, {"ids": scene_success_ids, "status": "SUCCESS"})
        if not response_commands:
            response_commands = [{"ids": [], "status": "ERROR", "errorCode": "deviceNotFound"}]
        return {"requestId": request_id, "payload": {"commands": response_commands}}

    return await smart_home.handle_smart_home_request(
        body,
        settings,
        pubsub_service,
        catalog_store=catalog_store,
        refresh_token_store=refresh_token_store,
    )
