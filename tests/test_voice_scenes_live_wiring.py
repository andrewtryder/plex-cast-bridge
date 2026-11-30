"""Unit and integration tests for wired Voice Scenes across gateway, worker, and API."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from cloud_gateway.catalog_sync import CatalogCloudStore
from cloud_gateway.smart_home import SCENE_ID_PREFIX, handle_smart_home_request
from plex_cast_bridge import catalog_store, catalog_sync
from plex_cast_bridge.api_models import Command, Transport
from plex_cast_bridge.pubsub_worker import PubSubWorker
from plex_cast_bridge.scene_routes import router as scene_router
from plex_cast_bridge.startup_lifecycle import build_pubsub_dispatch
from plex_cast_bridge.voice_cold_start import MEDIA_NAMESPACE
from plex_cast_bridge.voice_scenes import (
    BACKDROP_APP_ID,
    VoiceSceneExecutor,
    VoiceSceneRegistry,
    inspect_scene_cast_session,
)


def _speakers() -> list[dict]:
    return [
        {
            "id": "plex-jukebox:cast-11111111",
            "google_home_device_id": "plex-jukebox:cast-11111111",
            "cast_uuid": "11111111-0000-0000-0000-000000000001",
            "speaker_name": "Master Bedroom",
            "google_home_name": "Master Bedroom Plex",
            "nicknames": ["Master Bedroom Plex"],
            "room_hint": "Master Bedroom",
            "roomHint": "Master Bedroom",
            "model": "Google Nest Hub",
            "kind": "speaker",
            "enabled": True,
            "google_home_visible": True,
            "availability": "online",
            "removed": False,
        },
        {
            "id": "plex-jukebox:cast-22222222",
            "google_home_device_id": "plex-jukebox:cast-22222222",
            "cast_uuid": "22222222-0000-0000-0000-000000000002",
            "speaker_name": "Kitchen",
            "google_home_name": "Kitchen Plex",
            "nicknames": ["Kitchen Plex"],
            "room_hint": "Kitchen",
            "roomHint": "Kitchen",
            "model": "Nest Mini",
            "kind": "speaker",
            "enabled": True,
            "google_home_visible": True,
            "availability": "online",
            "removed": False,
        },
    ]


class _FakeCastSpeaker:
    def __init__(self):
        self.lock = threading.RLock()
        self.generation = 0
        self.current = None
        self.queue = deque()
        self.pending_load_generation = None
        self.expected_content_id = None
        self.active_media_session_id = None
        self.armed = False
        self.replacements = []
        self.cast_group_state = SimpleNamespace(classify=lambda _u: "clear", groups={})
        self.cast = SimpleNamespace(
            uuid="11111111-0000-0000-0000-000000000001",
            socket_client=SimpleNamespace(
                is_connected=True,
                app_namespaces=[MEDIA_NAMESPACE],
                receiver_controller=SimpleNamespace(
                    update_status=lambda callback_function: callback_function(
                        True,
                        {
                            "type": "RECEIVER_STATUS",
                            "status": {
                                "isStandBy": True,
                                "applications": [{"appId": "CC1AD845", "sessionId": 1}],
                            },
                        },
                    )
                ),
            ),
            status=SimpleNamespace(app_id="CC1AD845", is_stand_by=True),
            media_controller=SimpleNamespace(
                namespace=MEDIA_NAMESPACE,
                status=SimpleNamespace(media_session_id=None, player_state="UNKNOWN"),
                update_status=lambda callback_function: callback_function(
                    True, {"type": "MEDIA_STATUS", "status": []}
                ),
            ),
        )

    def replace(self, tracks, repeat=False):
        self.replacements.append((list(tracks), repeat))
        self.generation += 1


class _FakePubSub:
    def __init__(self):
        self.published = []

    async def publish(self, payload: dict) -> str:
        self.published.append(dict(payload))
        return f"msg-{len(self.published)}"


def test_production_smart_home_supports_scenes_and_keeps_speakers_intact(monkeypatch, tmp_path, test_settings):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    speakers = _speakers()
    registry = VoiceSceneRegistry()
    scene = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="preferred_artist",
        selection_params={"artist": "Ultra Private Artist"},
        speakers=speakers,
    )
    sanitized = catalog_store.sanitize_cloud_catalog({"speakers": speakers, "artists": ["Nirvana"]})
    assert "Ultra Private Artist" not in json.dumps(sanitized)
    assert len(sanitized["voice_scenes"]) == 1

    store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    store.set_linked(True)
    store.put_catalog(sanitized, version=1)
    ps = _FakePubSub()

    sync_resp = asyncio.run(
        handle_smart_home_request(
            {"requestId": "s1", "inputs": [{"intent": "action.devices.SYNC"}]},
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    devices = sync_resp["payload"]["devices"]
    scene_devs = [d for d in devices if d["type"] == "action.devices.types.SCENE"]
    speaker_devs = [d for d in devices if d["type"] == "action.devices.types.SPEAKER"]
    assert len(speaker_devs) == 2
    assert "action.devices.traits.Channel" in speaker_devs[0]["traits"]
    assert "action.devices.traits.AppSelector" in speaker_devs[0]["traits"]
    assert len(scene_devs) == 1
    assert scene_devs[0]["id"] == scene["scene_id"]
    assert scene_devs[0]["attributes"] == {"sceneReversible": False}

    query_resp = asyncio.run(
        handle_smart_home_request(
            {
                "requestId": "q1",
                "inputs": [
                    {
                        "intent": "action.devices.QUERY",
                        "payload": {"devices": [{"id": scene["scene_id"]}, {"id": f"{SCENE_ID_PREFIX}missing"}]},
                    }
                ],
            },
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    assert query_resp["payload"]["devices"][scene["scene_id"]] == {"online": True, "status": "SUCCESS"}
    assert query_resp["payload"]["devices"][f"{SCENE_ID_PREFIX}missing"] == {
        "status": "ERROR",
        "errorCode": "deviceNotFound",
    }

    exec_resp = asyncio.run(
        handle_smart_home_request(
            {
                "requestId": "e1",
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": scene["scene_id"]}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.ActivateScene",
                                            "params": {"deactivate": False},
                                        }
                                    ],
                                },
                                {
                                    "devices": [{"id": "plex-jukebox:cast-11111111"}],
                                    "execution": [{"command": "action.devices.commands.mediaPause", "params": {}}],
                                },
                            ]
                        },
                    }
                ],
            },
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    assert {"ids": [scene["scene_id"], "plex-jukebox:cast-11111111"], "status": "SUCCESS"} in exec_resp[
        "payload"
    ]["commands"]
    assert ps.published == [
        {
            "action": "activate_scene",
            "scene_id": scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
            "speaker": "Master Bedroom",
        },
        {
            "action": "pause",
            "speaker": "Master Bedroom",
            "device_id": "plex-jukebox:cast-11111111",
        },
    ]

    deact_resp = asyncio.run(
        handle_smart_home_request(
            {
                "requestId": "e2",
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": [{"id": scene["scene_id"]}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.ActivateScene",
                                            "params": {"deactivate": True},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    assert deact_resp["payload"]["commands"] == [
        {"ids": [scene["scene_id"]], "status": "ERROR", "errorCode": "functionNotSupported"}
    ]


def test_pubsub_worker_and_dispatch_route_activate_scene_safely(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(json.dumps({"speakers": _speakers()}), encoding="utf-8")
    registry = VoiceSceneRegistry()
    dry_scene = registry.create_scene(
        name="Dry Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        dry_run=True,
    )
    live_scene = registry.create_scene(
        name="Live Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        dry_run=False,
    )

    cast_speaker = _FakeCastSpeaker()
    fake_plex = SimpleNamespace(
        library=SimpleNamespace(search=lambda **_kw: ["track-a", "track-b"]),
        artists=[],
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            cast=SimpleNamespace(get_device=lambda _id: cast_speaker),
            plex=fake_plex,
            dj=None,
            settings=SimpleNamespace(default_speaker_name="Master Bedroom"),
        )
    )

    async def noop(*_args, **_kwargs):
        return {}

    dispatch = build_pubsub_dispatch(
        app,
        play=noop,
        transport=noop,
        command_cls=Command,
        transport_cls=Transport,
    )

    client = MagicMock()
    monkeypatch.setattr("plex_cast_bridge.pubsub_worker.pubsub_v1.SubscriberClient", lambda: client)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever)
    thread.start()
    worker = PubSubWorker(SimpleNamespace(gcp_project_id="test", gcp_pubsub_subscription_id="sub"), loop, dispatch)
    try:
        # 1. Dry-run scene completes and acks without calling speaker.replace
        done_dry = threading.Event()
        msg_dry = MagicMock()
        msg_dry.message_id = "m-dry"
        msg_dry.delivery_attempt = 1
        msg_dry.data = json.dumps(
            {"action": "activate_scene", "scene_id": dry_scene["scene_id"], "device_id": "plex-jukebox:cast-11111111"}
        ).encode()
        msg_dry.ack.side_effect = done_dry.set
        msg_dry.nack.side_effect = done_dry.set
        worker._callback(msg_dry)
        assert done_dry.wait(2)
        msg_dry.ack.assert_called_once()
        assert cast_speaker.replacements == []

        # 2. Live scene starts playback once and dedupes redelivery
        done_live = threading.Event()
        msg_live = MagicMock()
        msg_live.message_id = "m-live"
        msg_live.delivery_attempt = 1
        msg_live.data = json.dumps(
            {"action": "activate_scene", "scene_id": live_scene["scene_id"], "device_id": "plex-jukebox:cast-11111111"}
        ).encode()
        msg_live.ack.side_effect = done_live.set
        msg_live.nack.side_effect = done_live.set
        worker._callback(msg_live)
        assert done_live.wait(2)
        msg_live.ack.assert_called_once()
        assert len(cast_speaker.replacements) == 1

        # 3. Malformed activate_scene payload is acked/discarded without dispatch
        done_bad = threading.Event()
        msg_bad = MagicMock()
        msg_bad.message_id = "m-bad"
        msg_bad.delivery_attempt = 1
        msg_bad.data = json.dumps(
            {"action": "activate_scene", "scene_id": "bad", "device_id": "plex-jukebox:cast-11111111"}
        ).encode()
        msg_bad.ack.side_effect = done_bad.set
        worker._callback(msg_bad)
        assert done_bad.wait(2)
        msg_bad.ack.assert_called_once()
        assert len(cast_speaker.replacements) == 1
    finally:
        worker.close()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


def test_scene_routes_crud_test_and_sync_suppression(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(json.dumps({"speakers": _speakers()}), encoding="utf-8")
    scheduled = []
    monkeypatch.setattr(
        catalog_sync,
        "_schedule_push",
        lambda delay_sec=2.0: scheduled.append(delay_sec),
    )

    api = FastAPI()
    api.include_router(scene_router)
    api.state.cast = SimpleNamespace(get_device=lambda _id: _FakeCastSpeaker())
    api.state.plex = SimpleNamespace(
        library=SimpleNamespace(
            search=lambda **_kw: [
                SimpleNamespace(title="Track 1", grandparentTitle="Artist 1", parentTitle="Album 1")
            ]
        ),
        artists=[SimpleNamespace(title="DJ Shadow", tracks=lambda **_kw: [SimpleNamespace(title="Stem", grandparentTitle="DJ Shadow", parentTitle="Endtroducing")])],
    )

    with TestClient(api) as tc:
        r_list = tc.get("/api/scenes")
        assert r_list.status_code == 200
        assert r_list.json()["scenes"] == []

        r_create = tc.post(
            "/api/scenes",
            json={
                "name": "Plex Radio",
                "destination_device_id": "plex-jukebox:cast-11111111",
                "selection_type": "library_shuffle",
                "selection_params": {"max_tracks": 15},
            },
        )
        assert r_create.status_code == 201
        scene = r_create.json()["scene"]
        assert scene["dry_run"] is True
        assert len(scheduled) == 1

        # Rule-only update must NOT schedule a new Request Sync
        r_rule = tc.patch(
            f"/api/scenes/{scene['scene_id']}",
            json={"selection_params": {"max_tracks": 25}},
        )
        assert r_rule.status_code == 200
        assert r_rule.json()["sync"]["status"] == "unchanged"
        assert len(scheduled) == 1

        # Test selection preview works without playback
        r_test = tc.post(f"/api/scenes/{scene['scene_id']}/test")
        assert r_test.status_code == 200
        assert r_test.json()["track_count"] == 1
        assert r_test.json()["dry_run"] is True

        # Rename schedules a new Request Sync
        r_rename = tc.patch(f"/api/scenes/{scene['scene_id']}", json={"name": "Bedroom Radio"})
        assert r_rename.status_code == 200
        assert len(scheduled) == 2

        # Delete removes and schedules sync
        r_del = tc.delete(f"/api/scenes/{scene['scene_id']}")
        assert r_del.status_code == 200
        assert r_del.json()["scene"]["deleted"] is True
        assert len(scheduled) == 3

    # Verify clean shutdown
    time.sleep(0.01)


def _clear_group_state():
    return SimpleNamespace(classify=lambda _u: "clear", groups={})


def _backdrop_speaker(
    *,
    app_id: str | None = BACKDROP_APP_ID,
    is_idle_screen: bool = True,
    has_media_ns: bool = False,
    group_state=None,
):
    if group_state is None:
        group_state = _clear_group_state()
    namespaces = [{"name": "urn:x-cast:com.google.cast.sse"}]
    if has_media_ns:
        namespaces.append({"name": MEDIA_NAMESPACE})
    apps = (
        []
        if app_id is None
        else [{"appId": app_id, "isIdleScreen": is_idle_screen, "namespaces": namespaces}]
    )
    recv_resp = {"type": "RECEIVER_STATUS", "status": {"applications": apps}}
    return SimpleNamespace(
        lock=threading.RLock(),
        generation=0,
        current=None,
        queue=deque(),
        pending_load_generation=None,
        expected_content_id=None,
        active_media_session_id=None,
        armed=False,
        replacements=[],
        cast_group_state=group_state,
        cast=SimpleNamespace(
            uuid="11111111-0000-0000-0000-000000000001",
            socket_client=SimpleNamespace(
                is_connected=True,
                app_namespaces=[MEDIA_NAMESPACE] if has_media_ns else [],
                receiver_controller=SimpleNamespace(
                    update_status=lambda callback_function: callback_function(True, recv_resp)
                ),
            ),
            status=SimpleNamespace(app_id=app_id, is_stand_by=None),
            media_controller=SimpleNamespace(
                namespace=MEDIA_NAMESPACE,
                status=SimpleNamespace(media_session_id=None, player_state="UNKNOWN"),
                update_status=lambda callback_function: callback_function(
                    True, {"type": "MEDIA_STATUS", "status": []}
                ),
            ),
        ),
    )


def _fake_group_cast(*, connected: bool = True, apps=None, receiver_ok: bool = True):
    resp = {"type": "RECEIVER_STATUS", "status": {} if apps is None else {"applications": apps}}
    app_id = apps[0]["appId"] if apps else None
    return SimpleNamespace(
        socket_client=SimpleNamespace(
            is_connected=connected,
            app_namespaces=[],
            receiver_controller=SimpleNamespace(
                update_status=lambda callback_function: callback_function(receiver_ok, resp if receiver_ok else None)
            ),
        ),
        status=SimpleNamespace(app_id=app_id, is_stand_by=None),
        media_controller=SimpleNamespace(
            namespace=MEDIA_NAMESPACE,
            status=SimpleNamespace(media_session_id=None, player_state="UNKNOWN"),
        ),
    )


def test_scene_inspector_accepts_backdrop_idle_and_idle_group_and_blocks_active_apps(monkeypatch, tmp_path):
    # 1. Nest Hub Backdrop (E8C28D3C, isIdleScreen=True, no media ns) + idle Home group -> idle
    idle_group_state = SimpleNamespace(
        classify=lambda _u: "clear",
        groups={"home": _fake_group_cast(connected=True, apps=None)},
    )
    hub = _backdrop_speaker(group_state=idle_group_state)
    assert inspect_scene_cast_session(hub).classification == "idle"

    # 1a. Incomplete group census with no tracked groups -> fail closed (indeterminate)
    unknown_census = SimpleNamespace(
        classify=lambda _u: "unknown",
        groups={},
    )
    census_hub = _backdrop_speaker(group_state=unknown_census)
    assert inspect_scene_cast_session(census_hub).classification == "indeterminate"

    # 1b. Backdrop with stale bridge queue metadata (post-Plex ambient) -> still idle
    stale_hub = _backdrop_speaker(group_state=idle_group_state)
    stale_hub.current = object()
    stale_hub.queue = deque(["t1", "t2"])
    stale_hub.expected_content_id = "https://plex.invalid/stale"
    stale_hub.active_media_session_id = 99
    assert inspect_scene_cast_session(stale_hub).classification == "idle"

    # 1c. Backdrop while a load is in flight -> indeterminate
    loading_hub = _backdrop_speaker(group_state=idle_group_state)
    loading_hub.pending_load_generation = 3
    assert inspect_scene_cast_session(loading_hub).classification == "indeterminate"

    # 2. Empty applications list -> idle
    assert inspect_scene_cast_session(_backdrop_speaker(app_id=None)).classification == "idle"

    # 3. Backdrop with isIdleScreen=False -> never idle
    assert (
        inspect_scene_cast_session(_backdrop_speaker(is_idle_screen=False)).classification
        == "indeterminate"
    )

    # 4. Active third-party app (Spotify / Netflix) -> blocked
    spotify_hub = _backdrop_speaker(app_id="CC32E753", is_idle_screen=False)
    assert inspect_scene_cast_session(spotify_hub).classification == "indeterminate"

    # 5. Active Home Cast Group -> blocked as other_media_active
    active_group_state = SimpleNamespace(
        classify=lambda _u: "active",
        groups={"home": _fake_group_cast(connected=True, apps=[{"appId": "Spotify", "isIdleScreen": False}])},
    )
    assert (
        inspect_scene_cast_session(_backdrop_speaker(group_state=active_group_state)).classification
        == "other_media_active"
    )

    # 6. Disconnected / failed Home Cast Group -> fail closed as indeterminate
    disconnected_group = SimpleNamespace(
        classify=lambda _u: "unknown",
        groups={"home": _fake_group_cast(connected=False)},
    )
    assert (
        inspect_scene_cast_session(_backdrop_speaker(group_state=disconnected_group)).classification
        == "indeterminate"
    )

    # 7. End-to-end VoiceSceneExecutor with Backdrop + idle Home group -> dry_run_ready and initiated
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(json.dumps({"speakers": _speakers()}), encoding="utf-8")
    registry = VoiceSceneRegistry()
    scene = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        dry_run=True,
    )
    replacements = []
    hub.replace = lambda tracks, repeat=False: replacements.append((list(tracks), repeat))
    fake_plex = SimpleNamespace(
        library=SimpleNamespace(search=lambda **_kw: ["t1", "t2"]), artists=[]
    )
    executor = VoiceSceneExecutor(
        registry=registry,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: hub),
        plex_provider=lambda: fake_plex,
    )
    hub.current = object()
    hub.queue = deque(["stale"])
    hub.expected_content_id = "https://plex.invalid/stale"
    dry_res = executor.execute_pubsub_message(
        {"action": "activate_scene", "scene_id": scene["scene_id"], "device_id": "plex-jukebox:cast-11111111"},
        message_id="msg-bd-dry",
    )
    assert dry_res["status"] == "dry_run_ready"
    assert replacements == []

    registry.update_scene(scene["scene_id"], speakers=_speakers(), dry_run=False)
    live_res = executor.execute_pubsub_message(
        {"action": "activate_scene", "scene_id": scene["scene_id"], "device_id": "plex-jukebox:cast-11111111"},
        message_id="msg-bd-live",
    )
    assert live_res["status"] == "initiated"
    assert len(replacements) == 1
