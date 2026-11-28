"""Offline regression tests for the experimental Google Home Voice Scenes POC."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloud_gateway.catalog_sync import CatalogCloudStore
from cloud_gateway.smart_home import handle_smart_home_request
from plex_cast_bridge.voice_cold_start import (
    MEDIA_NAMESPACE,
    PubSubMessageDeduper,
)
from scripts.experiments.voice_scenes_poc import (
    DEFAULT_MAX_SYNCED_SCENES,
    LOCAL_ONLY_SCENE_KEYS,
    SCENE_ID_PREFIX,
    VoiceSceneExecutor,
    VoiceSceneRegistry,
    VoiceSceneSyncCoordinator,
    build_scene_sync_devices,
    handle_experimental_smart_home_request,
    sanitize_cloud_catalog_with_scenes,
    validate_scene_pubsub_message,
)


def _sample_speakers() -> list[dict]:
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
        {
            "id": "plex-jukebox:cast-33333333",
            "google_home_device_id": "plex-jukebox:cast-33333333",
            "cast_uuid": "33333333-0000-0000-0000-000000000003",
            "speaker_name": "Whole Home",
            "google_home_name": "Whole Home Plex",
            "nicknames": ["Whole Home Plex"],
            "room_hint": "House",
            "roomHint": "House",
            "model": "Google Cast Group",
            "kind": "group",
            "is_group": True,
            "enabled": True,
            "google_home_visible": True,
            "availability": "online",
            "removed": False,
        },
        {
            "id": "plex-jukebox:cast-44444444",
            "google_home_device_id": "plex-jukebox:cast-44444444",
            "cast_uuid": "44444444-0000-0000-0000-000000000004",
            "speaker_name": "Office",
            "google_home_name": "Office Plex",
            "nicknames": ["Office Plex"],
            "room_hint": "Office",
            "roomHint": "Office",
            "model": "Nest Audio",
            "kind": "speaker",
            "enabled": False,
            "google_home_visible": True,
            "availability": "online",
            "removed": False,
        },
        {
            "id": "plex-jukebox:cast-55555555",
            "google_home_device_id": "plex-jukebox:cast-55555555",
            "cast_uuid": "55555555-0000-0000-0000-000000000005",
            "speaker_name": "Garage",
            "google_home_name": "Garage Plex",
            "nicknames": ["Garage Plex"],
            "room_hint": "Garage",
            "roomHint": "Garage",
            "model": "Nest Mini",
            "kind": "speaker",
            "enabled": True,
            "google_home_visible": False,
            "availability": "online",
            "removed": False,
        },
    ]


def _base_catalog(speakers: list[dict] | None = None) -> dict:
    spks = speakers if speakers is not None else _sample_speakers()
    return {
        "genres": ["Rock", "Jazz"],
        "artists": ["Nirvana", "DJ Shadow"],
        "themes": ["Late night jazz"],
        "inputs": ["Master Bedroom", "Kitchen"],
        "speakers": spks,
        "voice_cold_start": {
            "plex-jukebox:cast-11111111": {
                "enabled": True,
                "selection": "artist",
                "artist": "Secret Cold Start Artist",
            }
        },
    }


def _receiver_response(*, app_id: str | None = "CC1AD845", standby: bool = True) -> dict:
    apps = [] if app_id is None else [{"appId": app_id, "sessionId": 1}]
    return {"type": "RECEIVER_STATUS", "status": {"isStandBy": standby, "applications": apps}}


def _media_response(*, session_id=None, player_state: str = "IDLE", content_id=None) -> dict:
    if session_id is None:
        return {"type": "MEDIA_STATUS", "status": []}
    return {
        "type": "MEDIA_STATUS",
        "status": [
            {
                "mediaSessionId": session_id,
                "playerState": player_state,
                "media": {"contentId": content_id},
            }
        ],
    }


class FakeCastSpeaker:
    def __init__(self, cast_uuid: str = "11111111-0000-0000-0000-000000000001"):
        self.lock = threading.RLock()
        self.generation = 0
        self.current = None
        self.queue = deque()
        self.pending_load_generation = None
        self.expected_content_id = None
        self.active_media_session_id = None
        self.armed = False
        self.replacements: list[tuple[list, bool]] = []
        self.receiver_payload = _receiver_response()
        self.media_payload = _media_response()
        self.receiver_success = True
        self.media_success = True
        self.cast_group_state = None
        self.cast = SimpleNamespace(
            uuid=cast_uuid,
            socket_client=SimpleNamespace(
                is_connected=True,
                app_namespaces=[MEDIA_NAMESPACE],
                receiver_controller=None,
            ),
            status=SimpleNamespace(app_id="CC1AD845", is_stand_by=True),
            media_controller=None,
        )

        def receiver_update(callback_function):
            callback_function(self.receiver_success, self.receiver_payload)

        def media_update(callback_function):
            callback_function(self.media_success, self.media_payload)

        self.cast.socket_client.receiver_controller = SimpleNamespace(update_status=receiver_update)
        self.cast.media_controller = SimpleNamespace(
            namespace=MEDIA_NAMESPACE,
            status=SimpleNamespace(media_session_id=None, player_state="UNKNOWN"),
            update_status=media_update,
        )

    def replace(self, tracks, repeat: bool = False):
        self.replacements.append((list(tracks), repeat))
        self.generation += 1


class FakeLibrary:
    def __init__(self, tracks=None):
        self.tracks = list(tracks) if tracks is not None else ["shuffle-1", "shuffle-2"]
        self.calls: list[dict] = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return list(self.tracks)


class FakePlex:
    def __init__(self, tracks=None, artists=None):
        self.library = FakeLibrary(tracks)
        self.artists = list(artists) if artists is not None else []


class FakePubSub:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.published: list[dict] = []

    async def publish(self, payload: dict) -> str:
        if self.fail:
            raise RuntimeError("Pub/Sub unavailable")
        self.published.append(dict(payload))
        return f"msg-{len(self.published)}"


def _run_async(coro):
    return asyncio.run(coro)


def _exec_scene(
    *,
    client_catalog: dict,
    test_settings,
    body: dict,
    pubsub: FakePubSub | None = None,
):
    store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    store.set_linked(True)
    store.put_catalog(client_catalog, version=1)
    ps = pubsub or FakePubSub()
    resp = _run_async(
        handle_experimental_smart_home_request(
            body,
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    return resp, ps, store


# ---------------------------------------------------------------------------
# Phase 1 + Dynamic Scene Registry & Sanitization Tests
# ---------------------------------------------------------------------------


def test_dynamic_scene_lifecycle_preserves_opaque_ids_and_rejects_conflicts(tmp_path):
    speakers = _sample_speakers()
    reg_path = tmp_path / "voice_scenes.json"
    registry = VoiceSceneRegistry(reg_path)

    radio = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        selection_params={"max_tracks": 25},
        speakers=speakers,
    )
    artist = registry.create_scene(
        name="Late Night Shadow",
        nicknames=["Shadow Mix"],
        destination_device_id="plex-jukebox:cast-22222222",
        selection_type="preferred_artist",
        selection_params={"artist": "DJ Shadow", "max_tracks": 15},
        speakers=speakers,
    )

    assert radio["scene_id"].startswith(SCENE_ID_PREFIX)
    assert artist["scene_id"].startswith(SCENE_ID_PREFIX)
    assert radio["scene_id"] != artist["scene_id"]
    assert radio["room_hint"] == "Master Bedroom"
    assert artist["room_hint"] == "Kitchen"

    # Reload across restart
    reloaded = VoiceSceneRegistry(reg_path)
    assert len(reloaded.list_scenes()) == 2
    assert reloaded.get_scene(radio["scene_id"])["name"] == "Plex Radio"

    # Rename & change rule keeps scene_id and created_at immutable
    updated = reloaded.update_scene(
        artist["scene_id"],
        speakers=speakers,
        name="DJ Shadow Set",
        selection_params={"artist": "DJ Shadow", "max_tracks": 20},
    )
    assert updated["scene_id"] == artist["scene_id"]
    assert updated["created_at"] == artist["created_at"]
    assert updated["name"] == "DJ Shadow Set"

    # Reject duplicate/conflicting scene names & speaker name conflicts
    with pytest.raises(ValueError, match="conflicts with an existing scene"):
        reloaded.create_scene(
            name="  plex radio ",
            destination_device_id="plex-jukebox:cast-11111111",
            selection_type="library_shuffle",
            speakers=speakers,
        )
    with pytest.raises(ValueError, match="conflicts with an existing Google Home speaker"):
        reloaded.create_scene(
            name="Master Bedroom Plex",
            destination_device_id="plex-jukebox:cast-11111111",
            selection_type="library_shuffle",
            speakers=speakers,
        )

    # Reject Cast Group, unexposed speaker, unknown speaker
    with pytest.raises(ValueError, match="Cast Groups"):
        reloaded.create_scene(
            name="Group Jam",
            destination_device_id="plex-jukebox:cast-33333333",
            selection_type="library_shuffle",
            speakers=speakers,
        )
    with pytest.raises(ValueError, match="not exposed"):
        reloaded.create_scene(
            name="Garage Jam",
            destination_device_id="plex-jukebox:cast-55555555",
            selection_type="library_shuffle",
            speakers=speakers,
        )
    with pytest.raises(ValueError, match="does not exist"):
        reloaded.create_scene(
            name="Ghost Jam",
            destination_device_id="plex-jukebox:missing",
            selection_type="library_shuffle",
            speakers=speakers,
        )

    # Disable & soft delete
    disabled = reloaded.update_scene(radio["scene_id"], speakers=speakers, enabled=False)
    assert disabled["enabled"] is False
    deleted = reloaded.delete_scene(radio["scene_id"])
    assert deleted["deleted"] is True
    assert deleted["google_home_visible"] is False
    assert reloaded.get_scene(radio["scene_id"]) is None
    assert reloaded.get_scene(radio["scene_id"], include_deleted=True)["sync_status"] == "deleted"


def test_registry_enforces_25_scene_sync_cap_and_rejects_duplicate_ids_on_load(tmp_path):
    speakers = _sample_speakers()
    reg_path = tmp_path / "voice_scenes.json"
    registry = VoiceSceneRegistry(reg_path)
    assert registry.max_synced_scenes == DEFAULT_MAX_SYNCED_SCENES == 25

    for idx in range(25):
        registry.create_scene(
            name=f"Preset {idx}",
            destination_device_id="plex-jukebox:cast-11111111",
            selection_type="library_shuffle",
            speakers=speakers,
        )

    with pytest.raises(ValueError, match="Cannot exceed 25"):
        registry.create_scene(
            name="Preset 26",
            destination_device_id="plex-jukebox:cast-11111111",
            selection_type="library_shuffle",
            speakers=speakers,
        )

    # Hidden local scene (google_home_visible=False) is allowed past the synced cap
    hidden = registry.create_scene(
        name="Local Draft Preset",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
        google_home_visible=False,
    )
    assert hidden["sync_status"] == "not_exposed"

    # Corrupted duplicate scene_id in registry file must fail closed
    raw = json.loads(reg_path.read_text(encoding="utf-8"))
    raw["scenes"].append(dict(raw["scenes"][0]))
    reg_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate scene_id"):
        registry.list_scenes()


def test_catalog_sanitization_keeps_private_selection_rules_local(tmp_path):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    registry.create_scene(
        name="Night Vibe",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="preferred_artist",
        selection_params={"artist": "Ultra Private Artist Name", "max_tracks": 12},
        speakers=speakers,
    )

    cloud_catalog = sanitize_cloud_catalog_with_scenes(_base_catalog(speakers), speakers, registry)
    encoded = json.dumps(cloud_catalog)

    assert "Ultra Private Artist Name" not in encoded
    assert "Secret Cold Start Artist" not in encoded
    assert "voice_cold_start" not in cloud_catalog
    assert len(cloud_catalog["voice_scenes"]) == 1
    cloud_scene = cloud_catalog["voice_scenes"][0]
    assert cloud_scene["name"] == "Night Vibe"
    assert cloud_scene["scene_reversible"] is False
    for forbidden_key in LOCAL_ONLY_SCENE_KEYS:
        assert forbidden_key not in cloud_scene


# ---------------------------------------------------------------------------
# Automatic Sync, Debouncing, Fingerprint Suppression & Failures
# ---------------------------------------------------------------------------


def test_dynamic_scene_sync_debounces_and_ignores_rule_or_library_only_edits(tmp_path):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    cloud_store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    cloud_store.set_linked(True)
    base_cat = _base_catalog(speakers)
    uploads: list[tuple[int, dict, bool]] = []

    def upload_fn(version: int, catalog: dict, request_sync: bool) -> dict:
        uploads.append((version, catalog, request_sync))
        meta = cloud_store.put_catalog(catalog, version)
        req_sync = cloud_store.request_sync() if request_sync else {"state": "skipped"}
        return {"meta": meta.to_dict(), "request_sync": req_sync}

    coord = VoiceSceneSyncCoordinator(
        registry=registry,
        speakers_provider=lambda: speakers,
        base_catalog_provider=lambda: base_cat,
        upload_fn=upload_fn,
        state_path=tmp_path / "sync_state.json",
        debounce_sec=0.05,
    )
    try:
        # 1. Create two scenes rapidly -> debounced into a single upload & Request Sync
        radio = registry.create_scene(
            name="Plex Radio",
            destination_device_id="plex-jukebox:cast-11111111",
            selection_type="library_shuffle",
            speakers=speakers,
        )
        coord.notify_change(reason="create_radio")
        artist = registry.create_scene(
            name="Artist Mix",
            destination_device_id="plex-jukebox:cast-22222222",
            selection_type="preferred_artist",
            selection_params={"artist": "Secret Artist A"},
            speakers=speakers,
        )
        coord.notify_change(reason="create_artist")

        deadline = time.monotonic() + 2.0
        while len(uploads) < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(uploads) == 1
        assert [s["id"] for s in cloud_store.load_catalog()["voice_scenes"]] == [
            radio["scene_id"],
            artist["scene_id"],
        ]
        assert registry.get_scene(radio["scene_id"])["sync_status"] == "synced"

        # 2. Local selection rule & library content change must NOT trigger Request Sync
        registry.update_scene(
            artist["scene_id"],
            speakers=speakers,
            selection_params={"artist": "Secret Artist B", "max_tracks": 10},
        )
        base_cat["artists"].append("New Library Artist")
        no_op = coord.notify_change(reason="rule_edit")
        assert no_op["status"] == "unchanged"
        assert no_op["sync_scheduled"] is False
        time.sleep(0.08)
        assert len(uploads) == 1

        # 3. Rename & disable trigger a new upload & Request Sync
        registry.update_scene(artist["scene_id"], speakers=speakers, name="Renamed Mix", enabled=False)
        res = coord.notify_change(reason="rename_disable")
        assert res["sync_scheduled"] is True
        coord.flush_now()
        assert len(uploads) == 2
        synced_names = [s["name"] for s in cloud_store.load_catalog()["voice_scenes"]]
        assert synced_names == ["Plex Radio", "Renamed Mix"]

        # 4. Delete removes from cloud catalog & Request Sync runs
        registry.delete_scene(artist["scene_id"])
        coord.notify_change(reason="delete")
        coord.flush_now()
        assert len(uploads) == 3
        assert [s["id"] for s in cloud_store.load_catalog()["voice_scenes"]] == [radio["scene_id"]]
    finally:
        coord.close()


def test_sync_handles_unlinked_and_failed_uploads_gracefully(tmp_path):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
    )

    cloud_store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    # Account unlinked -> upload succeeds, request_sync skipped, scene remains pending
    coord_unlinked = VoiceSceneSyncCoordinator(
        registry=registry,
        speakers_provider=lambda: speakers,
        base_catalog_provider=lambda: _base_catalog(speakers),
        upload_fn=lambda v, cat, req: {
            "meta": cloud_store.put_catalog(cat, v).to_dict(),
            "request_sync": cloud_store.request_sync() if req else {"state": "skipped"},
        },
        state_path=tmp_path / "sync_unlinked.json",
    )
    st = coord_unlinked.flush_now()
    assert st["last_catalog_upload"] == "succeeded"
    assert st["last_request_sync"]["state"] == "skipped"
    assert registry.list_scenes()[0]["sync_status"] == "pending"
    coord_unlinked.close()

    # Failing upload records retry attempt and failed scene status
    def failing_upload(_v, _cat, _req):
        raise RuntimeError("HTTP 503")

    coord_fail = VoiceSceneSyncCoordinator(
        registry=registry,
        speakers_provider=lambda: speakers,
        base_catalog_provider=lambda: _base_catalog(speakers),
        upload_fn=failing_upload,
        state_path=tmp_path / "sync_fail.json",
    )
    fail_state = coord_fail.flush_now()
    assert fail_state["last_push_status"] == "failed"
    assert fail_state["retry_attempt"] == 1
    assert registry.list_scenes()[0]["sync_status"] == "failed"
    coord_fail.close()


# ---------------------------------------------------------------------------
# Phase 3: Cloud-to-Cloud SYNC / QUERY / EXECUTE Regression Tests
# ---------------------------------------------------------------------------


def test_sync_emits_valid_scenes_and_leaves_speakers_unchanged(tmp_path, test_settings):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    s1 = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    s2 = registry.create_scene(
        name="Shadow Radio",
        destination_device_id="plex-jukebox:cast-22222222",
        selection_type="preferred_artist",
        selection_params={"artist": "DJ Shadow"},
        speakers=speakers,
    )
    catalog = sanitize_cloud_catalog_with_scenes(_base_catalog(speakers), speakers, registry)
    # Inject invalid/duplicate/deleted/removed-speaker scenes to verify filtering
    catalog["voice_scenes"].extend(
        [
            {"id": "bad-prefix", "name": "Bad", "destination_device_id": "plex-jukebox:cast-11111111", "google_home_visible": True},
            {"id": f"{SCENE_ID_PREFIX}deleted", "name": "Deleted", "destination_device_id": "plex-jukebox:cast-11111111", "google_home_visible": True, "deleted": True},
            {"id": f"{SCENE_ID_PREFIX}hidden", "name": "Hidden", "destination_device_id": "plex-jukebox:cast-11111111", "google_home_visible": False},
            {"id": f"{SCENE_ID_PREFIX}unexposed_spk", "name": "Garage", "destination_device_id": "plex-jukebox:cast-55555555", "google_home_visible": True},
        ]
    )

    store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    store.set_linked(True)
    store.put_catalog(catalog, version=1)
    ps = FakePubSub()
    sync_req = {"requestId": "sync-1", "inputs": [{"intent": "action.devices.SYNC"}]}

    prod_resp = _run_async(handle_smart_home_request(sync_req, test_settings, ps, catalog_store=store))
    exp_resp = _run_async(
        handle_experimental_smart_home_request(sync_req, test_settings, ps, catalog_store=store)
    )

    prod_speakers = [
        d for d in prod_resp["payload"]["devices"] if d["type"] == "action.devices.types.SPEAKER"
    ]
    exp_devices = exp_resp["payload"]["devices"]
    exp_speakers = [d for d in exp_devices if d["type"] == "action.devices.types.SPEAKER"]
    exp_scenes = [d for d in exp_devices if d["type"] == "action.devices.types.SCENE"]

    # Production SPEAKER devices (including Channel & AppSelector) must be untouched
    assert exp_speakers == prod_speakers
    assert "action.devices.traits.Channel" in exp_speakers[0]["traits"]
    assert "action.devices.traits.AppSelector" in exp_speakers[0]["traits"]

    assert [d["id"] for d in exp_scenes] == [s1["scene_id"], s2["scene_id"]]
    for scene_dev in exp_scenes:
        assert scene_dev["traits"] == ["action.devices.traits.Scene"]
        assert scene_dev["attributes"] == {"sceneReversible": False}
        assert scene_dev["willReportState"] is False

    # Cap enforcement in build_scene_sync_devices
    assert len(build_scene_sync_devices(catalog, max_synced_scenes=1)) == 1


def test_query_handles_scenes_and_speakers_accurately(tmp_path, test_settings):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    active = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    disabled = registry.create_scene(
        name="Disabled Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
        enabled=False,
    )
    on_disabled_spk = registry.create_scene(
        name="Office Scene",
        destination_device_id="plex-jukebox:cast-44444444",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    catalog = sanitize_cloud_catalog_with_scenes(_base_catalog(speakers), speakers, registry)

    resp, _, _ = _exec_scene(
        client_catalog=catalog,
        test_settings=test_settings,
        body={
            "requestId": "q-1",
            "inputs": [
                {
                    "intent": "action.devices.QUERY",
                    "payload": {
                        "devices": [
                            {"id": "plex-jukebox:cast-11111111"},
                            {"id": active["scene_id"]},
                            {"id": disabled["scene_id"]},
                            {"id": on_disabled_spk["scene_id"]},
                            {"id": f"{SCENE_ID_PREFIX}unknown"},
                        ]
                    },
                }
            ],
        },
    )
    devices = resp["payload"]["devices"]
    assert devices["plex-jukebox:cast-11111111"] == {"online": True, "status": "SUCCESS"}
    assert devices[active["scene_id"]] == {"online": True, "status": "SUCCESS"}
    assert devices[disabled["scene_id"]] == {"online": False, "status": "SUCCESS"}
    assert devices[on_disabled_spk["scene_id"]] == {"online": False, "status": "SUCCESS"}
    assert devices[f"{SCENE_ID_PREFIX}unknown"] == {"status": "ERROR", "errorCode": "deviceNotFound"}


def test_execute_activates_scenes_handles_multiple_devices_and_rejects_invalid_requests(
    tmp_path, test_settings
):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    s1 = registry.create_scene(
        name="Plex Radio",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    s2 = registry.create_scene(
        name="Kitchen Jazz",
        destination_device_id="plex-jukebox:cast-22222222",
        selection_type="preferred_artist",
        selection_params={"artist": "DJ Shadow"},
        speakers=speakers,
    )
    disabled_scene = registry.create_scene(
        name="Muted Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
        enabled=False,
    )
    on_disabled_speaker = registry.create_scene(
        name="Office Scene",
        destination_device_id="plex-jukebox:cast-44444444",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    deleted_scene = registry.create_scene(
        name="Old Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=speakers,
    )
    registry.delete_scene(deleted_scene["scene_id"])
    catalog = sanitize_cloud_catalog_with_scenes(_base_catalog(speakers), speakers, registry)

    # 1. Valid ActivateScene across multiple scenes + a valid speaker transport command
    resp, ps, _ = _exec_scene(
        client_catalog=catalog,
        test_settings=test_settings,
        body={
            "requestId": "exec-multi",
            "inputs": [
                {
                    "intent": "action.devices.EXECUTE",
                    "payload": {
                        "commands": [
                            {
                                "devices": [
                                    {"id": s1["scene_id"]},
                                    {"id": s2["scene_id"]},
                                    {"id": disabled_scene["scene_id"]},
                                    {"id": on_disabled_speaker["scene_id"]},
                                    {"id": deleted_scene["scene_id"]},
                                    {"id": f"{SCENE_ID_PREFIX}nonexistent"},
                                ],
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
    )
    cmds = resp["payload"]["commands"]
    assert {"ids": [s1["scene_id"], s2["scene_id"]], "status": "SUCCESS"} in cmds
    assert {"ids": ["plex-jukebox:cast-11111111"], "status": "SUCCESS"} in cmds
    assert {"ids": [disabled_scene["scene_id"]], "status": "ERROR", "errorCode": "deviceTurnedOff"} in cmds
    assert {"ids": [on_disabled_speaker["scene_id"]], "status": "ERROR", "errorCode": "deviceTurnedOff"} in cmds
    assert {"ids": [deleted_scene["scene_id"]], "status": "ERROR", "errorCode": "deviceNotFound"} in cmds
    assert {"ids": [f"{SCENE_ID_PREFIX}nonexistent"], "status": "ERROR", "errorCode": "deviceNotFound"} in cmds

    assert ps.published == [
        {
            "action": "activate_scene",
            "scene_id": s1["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
            "speaker": "Master Bedroom",
        },
        {
            "action": "activate_scene",
            "scene_id": s2["scene_id"],
            "device_id": "plex-jukebox:cast-22222222",
            "speaker": "Kitchen",
        },
        {
            "action": "pause",
            "speaker": "Master Bedroom",
            "device_id": "plex-jukebox:cast-11111111",
        },
    ]

    # 2. Deactivation, malformed params, unsupported command, and ActivateScene on SPEAKER
    bad_cases = [
        (
            [{"command": "action.devices.commands.ActivateScene", "params": {"deactivate": True}}],
            "functionNotSupported",
        ),
        (
            [{"command": "action.devices.commands.ActivateScene", "params": {}}],
            "hardError",
        ),
        (
            [{"command": "action.devices.commands.ActivateScene", "params": {"deactivate": "false"}}],
            "hardError",
        ),
        (
            [{"command": "action.devices.commands.OnOff", "params": {"on": True}}],
            "notSupported",
        ),
    ]
    for execution, expected_err in bad_cases:
        bad_resp, bad_ps, _ = _exec_scene(
            client_catalog=catalog,
            test_settings=test_settings,
            body={
                "requestId": "exec-bad",
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {"commands": [{"devices": [{"id": s1["scene_id"]}], "execution": execution}]},
                    }
                ],
            },
        )
        assert bad_resp["payload"]["commands"] == [
            {"ids": [s1["scene_id"]], "status": "ERROR", "errorCode": expected_err}
        ]
        assert bad_ps.published == []

    # ActivateScene sent to SPEAKER must be rejected by production SPEAKER parser
    spk_resp, spk_ps, _ = _exec_scene(
        client_catalog=catalog,
        test_settings=test_settings,
        body={
            "requestId": "exec-spk-scene",
            "inputs": [
                {
                    "intent": "action.devices.EXECUTE",
                    "payload": {
                        "commands": [
                            {
                                "devices": [{"id": "plex-jukebox:cast-11111111"}],
                                "execution": [
                                    {"command": "action.devices.commands.ActivateScene", "params": {"deactivate": False}}
                                ],
                            }
                        ]
                    },
                }
            ],
        },
    )
    assert spk_resp["payload"]["commands"] == [
        {"ids": ["plex-jukebox:cast-11111111"], "status": "ERROR", "errorCode": "notSupported"}
    ]
    assert spk_ps.published == []


# ---------------------------------------------------------------------------
# Phase 2 & 3: Local Executor Playback Safety & Edge-Case Regression Tests
# ---------------------------------------------------------------------------


def _executor_fixture(
    tmp_path: Path,
    *,
    selection_type: str = "library_shuffle",
    selection_params: dict | None = None,
    dry_run: bool = False,
    duplicate_window: float = 20.0,
    deduper: PubSubMessageDeduper | None = None,
    tracks=None,
    artists=None,
    speaker_uuid: str = "11111111-0000-0000-0000-000000000001",
):
    speakers = _sample_speakers()
    registry = VoiceSceneRegistry(tmp_path / "voice_scenes.json")
    scene = registry.create_scene(
        name="Test Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type=selection_type,
        selection_params=selection_params,
        speakers=speakers,
    )
    cast_speaker = FakeCastSpeaker(cast_uuid=speaker_uuid)
    plex = FakePlex(tracks=tracks, artists=artists)
    selected_plex = {"plex": plex}
    executor = VoiceSceneExecutor(
        registry=registry,
        speakers_provider=lambda: speakers,
        cast=SimpleNamespace(get_device=lambda _dev_id: cast_speaker),
        plex_provider=lambda: selected_plex["plex"],
        message_deduper=deduper or PubSubMessageDeduper(tmp_path / "dedupe.json"),
        duplicate_window=duplicate_window,
        dry_run=dry_run,
    )
    payload = {
        "action": "activate_scene",
        "scene_id": scene["scene_id"],
        "device_id": "plex-jukebox:cast-11111111",
        "speaker": "Master Bedroom",
    }
    return executor, registry, speakers, scene, cast_speaker, selected_plex, payload


def test_executor_dry_run_resolves_without_playback_side_effects(tmp_path):
    executor, _reg, _spks, _scene, cast_speaker, _plex, payload = _executor_fixture(
        tmp_path, dry_run=True
    )
    result = executor.execute_pubsub_message(payload, message_id="m-dry-1")
    assert result["status"] == "dry_run_ready"
    assert result["track_count"] == 2
    assert not cast_speaker.replacements


def test_executor_live_library_shuffle_and_preferred_artist(tmp_path):
    executor, _reg, _spks, _scene, cast_speaker, selected_plex, payload = _executor_fixture(
        tmp_path,
        selection_type="library_shuffle",
        selection_params={"max_tracks": 15},
        dry_run=False,
    )
    res = executor.execute_pubsub_message(payload, message_id="m-live-1")
    assert res["status"] == "initiated"
    assert selected_plex["plex"].library.calls == [{"libtype": "track", "sort": "random", "maxresults": 15}]
    assert len(cast_speaker.replacements) == 1
    assert cast_speaker.replacements[0][1] is False

    # Preferred artist exact unique match
    dj_shadow = SimpleNamespace(title="DJ Shadow", tracks=lambda maxresults=25: ["t1", "t2", "t3"])
    ex2, _r2, _s2, _sc2, cs2, _p2, pl2 = _executor_fixture(
        tmp_path / "artist",
        selection_type="preferred_artist",
        selection_params={"artist": "dj shadow", "max_tracks": 10},
        artists=[dj_shadow],
        dry_run=False,
    )
    res2 = ex2.execute_pubsub_message(pl2, message_id="m-live-2")
    assert res2["status"] == "initiated"
    assert res2["track_count"] == 3
    assert set(cs2.replacements[0][0]) == {"t1", "t2", "t3"}


def test_executor_suppresses_duplicate_pubsub_delivery_across_restarts(tmp_path):
    deduper1 = PubSubMessageDeduper(tmp_path / "dedupe.json")
    ex1, reg, spks, _sc, cs1, sp, payload = _executor_fixture(
        tmp_path, deduper=deduper1, duplicate_window=0.0, dry_run=False
    )
    assert ex1.execute_pubsub_message(payload, message_id="pubsub-dup-1")["status"] == "initiated"

    deduper2 = PubSubMessageDeduper(tmp_path / "dedupe.json")
    ex2 = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=lambda: spks,
        cast=SimpleNamespace(get_device=lambda _id: cs1),
        plex_provider=lambda: sp["plex"],
        message_deduper=deduper2,
        duplicate_window=0.0,
        dry_run=False,
    )
    assert ex2.execute_pubsub_message(payload, message_id="pubsub-dup-1")["status"] == "duplicate_suppressed"
    assert len(cs1.replacements) == 1


def test_executor_concurrent_messages_start_at_most_once(tmp_path):
    ex, _reg, _spks, _sc, cs, _sp, payload = _executor_fixture(
        tmp_path, deduper=PubSubMessageDeduper(tmp_path / "dedupe.json"), dry_run=False
    )
    barrier = threading.Barrier(3)
    results = []

    def run(msg_id: str):
        barrier.wait()
        results.append(ex.execute_pubsub_message(payload, message_id=msg_id))

    threads = [threading.Thread(target=run, args=(f"msg-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    barrier.wait()
    for t in threads:
        t.join()
    assert len(cs.replacements) == 1
    assert sorted(r["status"] for r in results) == ["duplicate_suppressed", "initiated"]


@pytest.mark.parametrize(
    ("app_id", "standby", "player_state", "session_id", "content_id", "owned"),
    [
        ("CC1AD845", False, "PLAYING", 7, "https://external.invalid/song.mp3", False),
        ("CC1AD845", False, "PAUSED", 8, "https://external.invalid/song.mp3", False),
        ("Netflix", False, "IDLE", None, None, False),
        ("CC1AD845", False, "PLAYING", 9, "http://plex.invalid/owned.mp3", True),
        ("CC1AD845", False, "PAUSED", 10, "http://plex.invalid/owned.mp3", True),
    ],
)
def test_executor_never_replaces_active_or_paused_playback(
    tmp_path, app_id, standby, player_state, session_id, content_id, owned
):
    executor, _reg, _spks, _sc, cast_speaker, _plex, payload = _executor_fixture(tmp_path, dry_run=False)
    cast_speaker.cast.status = SimpleNamespace(app_id=app_id, is_stand_by=standby)
    cast_speaker.receiver_payload = _receiver_response(app_id=app_id, standby=standby)
    cast_speaker.media_payload = _media_response(
        session_id=session_id, player_state=player_state, content_id=content_id
    )
    if owned:
        cast_speaker.current = object()
        cast_speaker.active_media_session_id = session_id
        cast_speaker.expected_content_id = content_id

    result = executor.execute_pubsub_message(payload, message_id="m-active")
    assert result["status"].startswith("skipped_")
    assert not cast_speaker.replacements


def test_executor_blocks_active_cast_group_membership_and_mid_selection_group_race(tmp_path):
    # 1. Individual idle while group is active -> skipped
    executor, _reg, _spks, _sc, cast_speaker, _plex, payload = _executor_fixture(tmp_path, dry_run=False)
    cast_speaker.cast_group_state = SimpleNamespace(classify=lambda _uuid: "active")
    res = executor.execute_pubsub_message(payload, message_id="m-grp-1")
    assert res["status"] == "skipped_other_media_active"
    assert not cast_speaker.replacements

    # 2. Group becomes active during Plex selection -> blocked during revalidation
    ex2, _r2, _s2, _sc2, cs2, sp2, pl2 = _executor_fixture(tmp_path / "race", dry_run=False)
    group_status = {"state": "clear"}
    cs2.cast_group_state = SimpleNamespace(classify=lambda _uuid: group_status["state"])

    def start_group_during_search(**_kwargs):
        group_status["state"] = "active"
        return ["t1"]

    sp2["plex"].library.search = start_group_during_search
    res2 = ex2.execute_pubsub_message(pl2, message_id="m-grp-2")
    assert res2["status"] == "revalidation_other_media_active"
    assert not cs2.replacements


def test_executor_blocks_uuid_mismatch_plex_disconnect_queue_change_and_missing_artist(tmp_path):
    # 1. Cast UUID mismatch
    ex_uuid, _r, _s, _sc, cs_uuid, _p, pl_uuid = _executor_fixture(
        tmp_path / "uuid", speaker_uuid="99999999-0000-0000-0000-000000000009", dry_run=False
    )
    assert ex_uuid.execute_pubsub_message(pl_uuid, message_id="m-1")["status"] == "cast_uuid_mismatch"
    assert not cs_uuid.replacements

    # 2. Plex disconnects during selection
    ex_plex, _r, _s, _sc, cs_plex, sp_plex, pl_plex = _executor_fixture(tmp_path / "plex", dry_run=False)

    def drop_plex(**_kwargs):
        sp_plex["plex"] = None
        return ["stale-track"]

    sp_plex["plex"].library.search = drop_plex
    assert ex_plex.execute_pubsub_message(pl_plex, message_id="m-2")["status"] == "plex_changed"
    assert not cs_plex.replacements

    # 3. Queue generation changes during selection
    ex_q, _r, _s, _sc, cs_q, sp_q, pl_q = _executor_fixture(tmp_path / "queue", dry_run=False)

    def bump_queue(**_kwargs):
        cs_q.generation += 1
        return ["track"]

    sp_q["plex"].library.search = bump_queue
    assert ex_q.execute_pubsub_message(pl_q, message_id="m-3")["status"] == "queue_changed"
    assert not cs_q.replacements

    # 4. Missing or ambiguous preferred artist -> fails without substitution
    ex_miss, _r, _s, _sc, cs_miss, sp_miss, pl_miss = _executor_fixture(
        tmp_path / "miss",
        selection_type="preferred_artist",
        selection_params={"artist": "Missing Artist"},
        artists=[],
        dry_run=False,
    )
    assert ex_miss.execute_pubsub_message(pl_miss, message_id="m-4")["status"] == "selection_failed"
    assert not cs_miss.replacements

    sp_miss["plex"].artists = [
        SimpleNamespace(title="Missing Artist", tracks=lambda **_kw: ["a"]),
        SimpleNamespace(title="Missing Artist", tracks=lambda **_kw: ["b"]),
    ]
    assert ex_miss.execute_pubsub_message(pl_miss, message_id="m-5")["status"] == "selection_failed"
    assert not cs_miss.replacements


def test_executor_rejects_malformed_and_spoofed_messages_without_playback(tmp_path):
    executor, reg, _spks, scene, cast_speaker, _plex, payload = _executor_fixture(tmp_path, dry_run=False)

    malformed_inputs = [
        None,
        "not-a-dict",
        {"action": "play", "query": "Pink Floyd", "device_id": "plex-jukebox:cast-11111111"},
        {"action": "activate_scene", "scene_id": "bad-id", "device_id": "plex-jukebox:cast-11111111"},
        {**payload, "volume": 0.5},
        {**payload, "query": "injected"},
    ]
    for bad in malformed_inputs:
        with pytest.raises(ValueError):
            validate_scene_pubsub_message(bad)
        assert executor.execute_pubsub_message(bad)["status"] == "malformed_rejected"

    # Spoofed destination device_id that doesn't match the scene's bound speaker
    spoofed = {**payload, "device_id": "plex-jukebox:cast-22222222"}
    assert executor.execute_pubsub_message(spoofed)["status"] == "destination_mismatch"

    # Deleted scene cannot execute locally
    reg.delete_scene(scene["scene_id"])
    assert executor.execute_pubsub_message(payload)["status"] == "scene_deleted"
    assert not cast_speaker.replacements
