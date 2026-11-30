"""Tests for generic built-in Voice Scene templates, bulk API, and safety policies."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from fastapi import FastAPI
from fastapi.testclient import TestClient
from plexapi.library import MusicSection

from cloud_gateway.catalog_sync import CatalogCloudStore
from cloud_gateway.smart_home import handle_smart_home_request
from plex_cast_bridge import catalog_store, catalog_sync, mix_ai, music_index
from plex_cast_bridge.scene_routes import router as scene_router
from plex_cast_bridge.scene_templates import (
    BUILTIN_TEMPLATE_ORDER,
    check_template_availability,
    resolve_scene_selection,
)
from plex_cast_bridge.voice_cold_start import MEDIA_NAMESPACE
from plex_cast_bridge.voice_scenes import (
    BACKDROP_APP_ID,
    LOCAL_ONLY_SCENE_KEYS,
    VoiceSceneExecutor,
    VoiceSceneRegistry,
)


def _speakers() -> list[dict]:
    return [
        {
            "id": "plex-jukebox:cast-11111111",
            "google_home_device_id": "plex-jukebox:cast-11111111",
            "cast_uuid": "11111111-0000-0000-0000-000000000001",
            "speaker_name": "Room Alpha",
            "google_home_name": "Room Alpha Plex",
            "nicknames": ["Room Alpha Plex"],
            "room_hint": "Room Alpha",
            "roomHint": "Room Alpha",
            "model": "Smart Display",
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
            "speaker_name": "Room Beta",
            "google_home_name": "Room Beta Plex",
            "nicknames": ["Room Beta Plex"],
            "room_hint": "Room Beta",
            "roomHint": "Room Beta",
            "model": "Smart Speaker",
            "kind": "speaker",
            "enabled": True,
            "google_home_visible": True,
            "availability": "online",
            "removed": False,
        },
    ]


class _FakeXmlPlexServer:
    """In-memory Plex XML server supporting real plexapi.library.MusicSection queries."""

    def __init__(
        self,
        *,
        server_id: str = "srv-alpha",
        tracks: list[dict] | None = None,
        sorts: list[str] | None = None,
        filters: list[str] | None = None,
        genres: list[str] | None = None,
        moods: list[str] | None = None,
    ):
        self.machineIdentifier = server_id
        self.tracks = list(tracks or [])
        self.sorts = list(
            sorts if sorts is not None else ["random", "addedAt", "userRating", "viewCount"]
        )
        self.filters = list(
            filters if filters is not None else ["genre", "mood", "userRating"]
        )
        self.genres = list(genres or [])
        self.moods = list(moods or [])
        self.requests: list[tuple[str, dict]] = []

        # Group albums & artists from synthetic tracks.
        self.albums_by_key: dict[str, list[dict]] = {}
        self.artists_by_key: dict[str, list[dict]] = {}
        for tr in self.tracks:
            self.albums_by_key.setdefault(str(tr["album_key"]), []).append(tr)
            self.artists_by_key.setdefault(str(tr["artist_key"]), []).append(tr)

    def _track_el(self, parent: ET.Element, tr: dict) -> None:
        attrs = {
            "type": "track",
            "ratingKey": str(tr["rating_key"]),
            "key": f"/library/metadata/{tr['rating_key']}",
            "title": tr["title"],
            "grandparentTitle": tr["artist"],
            "grandparentRatingKey": str(tr["artist_key"]),
            "parentTitle": tr["album"],
            "parentRatingKey": str(tr["album_key"]),
            "parentLeafCount": str(len(self.albums_by_key[str(tr["album_key"])])),
            "addedAt": str(tr.get("added_at", 1700000000)),
        }
        if tr.get("user_rating") is not None:
            attrs["userRating"] = str(tr["user_rating"])
        if tr.get("view_count") is not None:
            attrs["viewCount"] = str(tr["view_count"])
        if tr.get("year") is not None:
            attrs["year"] = str(tr["year"])
        el = ET.SubElement(parent, "Track", **attrs)
        for g in tr.get("genres") or ():
            ET.SubElement(el, "Genre", tag=g)
        for m in tr.get("moods") or ():
            ET.SubElement(el, "Mood", tag=m)

    def _album_el(self, parent: ET.Element, album_key: str, trs: list[dict]) -> None:
        first = trs[0]
        el = ET.SubElement(
            parent,
            "Directory",
            type="album",
            ratingKey=album_key,
            key=f"/library/metadata/{album_key}/children",
            title=first["album"],
            parentTitle=first["artist"],
            parentRatingKey=str(first["artist_key"]),
            leafCount=str(len(trs)),
        )
        for g in first.get("genres") or ():
            ET.SubElement(el, "Genre", tag=g)
        for m in first.get("moods") or ():
            ET.SubElement(el, "Mood", tag=m)

    def _artist_el(self, parent: ET.Element, artist_key: str, trs: list[dict]) -> None:
        first = trs[0]
        el = ET.SubElement(
            parent,
            "Directory",
            type="artist",
            ratingKey=artist_key,
            key=f"/library/metadata/{artist_key}/children",
            title=first["artist"],
        )
        for g in first.get("genres") or ():
            ET.SubElement(el, "Genre", tag=g)
        for m in first.get("moods") or ():
            ET.SubElement(el, "Mood", tag=m)

    def fetchItem(self, rating_key):
        rk = str(rating_key)
        for tr in self.tracks:
            if str(tr["rating_key"]) == rk:
                root = ET.Element("MediaContainer", size="1")
                self._track_el(root, tr)
                from plexapi.audio import Track

                return Track(self, root[0])
        raise KeyError(rk)

    def query(self, path, headers=None, params=None):
        headers = headers or {}
        self.requests.append((path, dict(headers)))
        parsed = urlsplit(path)
        qs = parse_qs(parsed.query)
        start = int(headers.get("X-Plex-Container-Start", 0))
        size = int(headers.get("X-Plex-Container-Size", 100))

        # Filters / sorts metadata discovery for plexapi.library.LibrarySection
        if parsed.path.endswith("/filters") or (parsed.path.endswith("/all") and qs.get("includeMeta") == ["1"]):
            root = ET.Element("MediaContainer")
            meta = ET.SubElement(root, "Meta")
            for lib_num, lib_str in (("8", "artist"), ("9", "album"), ("10", "track")):
                t_el = ET.SubElement(meta, "Type", type=lib_str, key=lib_num, title=lib_str.title())
                for flt in self.filters:
                    ET.SubElement(t_el, "Filter", filter=flt, filterType="string", title=flt)
                    ftype = "float" if flt == "userRating" else "string"
                    ET.SubElement(t_el, "Field", key=f"{lib_str}.{flt}", type=ftype, title=flt)
                for srt in self.sorts:
                    ET.SubElement(t_el, "Sort", key=srt, defaultDirection="asc", title=srt)
            ft_str = ET.SubElement(meta, "FieldType", type="string")
            ET.SubElement(ft_str, "Operator", key="=", title="is")
            ft_flt = ET.SubElement(meta, "FieldType", type="float")
            ET.SubElement(ft_flt, "Operator", key=">>", title="is greater than")
            return root

        if parsed.path.endswith("/genre"):
            root = ET.Element("MediaContainer")
            for g in self.genres:
                ET.SubElement(root, "Directory", key=g, title=g)
            return root

        if parsed.path.endswith("/mood"):
            root = ET.Element("MediaContainer")
            for m in self.moods:
                ET.SubElement(root, "Directory", key=m, title=m)
            return root

        if parsed.path.endswith("/children"):
            parts = parsed.path.strip("/").split("/")
            item_key = parts[2]
            if item_key in self.albums_by_key:
                items = list(self.albums_by_key[item_key])
                root = ET.Element("MediaContainer", size=str(len(items)))
                for tr in items[start : start + size]:
                    self._track_el(root, tr)
                return root

        if parsed.path.endswith("/allLeaves"):
            parts = parsed.path.strip("/").split("/")
            item_key = parts[2]
            items = list(self.artists_by_key.get(item_key, ()))
            root = ET.Element("MediaContainer", size=str(len(items)))
            for tr in items[start : start + size]:
                self._track_el(root, tr)
            return root

        req_type = (qs.get("type") or ["10"])[0]
        sort_val = (qs.get("sort") or [""])[0]

        if req_type == "9":
            album_keys = list(self.albums_by_key.keys())
            root = ET.Element("MediaContainer", size=str(len(album_keys)))
            for ak in album_keys[start : start + size]:
                self._album_el(root, ak, self.albums_by_key[ak])
            return root

        if req_type == "8":
            artist_keys = list(self.artists_by_key.keys())
            root = ET.Element("MediaContainer", size=str(len(artist_keys)))
            for ak in artist_keys[start : start + size]:
                self._artist_el(root, ak, self.artists_by_key[ak])
            return root

        # Track search (type=10)
        matched = list(self.tracks)
        genre_vals = qs.get("track.genre") or qs.get("genre")
        if genre_vals:
            want_g = {x.casefold() for x in genre_vals}
            matched = [t for t in matched if {g.casefold() for g in t.get("genres") or ()} & want_g]
        mood_vals = qs.get("track.mood") or qs.get("mood")
        if mood_vals:
            want_m = {x.casefold() for x in mood_vals}
            matched = [t for t in matched if {m.casefold() for m in t.get("moods") or ()} & want_m]
        if "track.userRating>>" in qs:
            thresh = float(qs["track.userRating>>"][0])
            matched = [t for t in matched if (t.get("user_rating") or 0.0) > thresh]

        if "addedAt:desc" in sort_val:
            matched.sort(key=lambda t: t.get("added_at", 0), reverse=True)
        elif "userRating:desc" in sort_val:
            matched.sort(key=lambda t: t.get("user_rating") or -1.0, reverse=True)
        elif "viewCount:desc" in sort_val:
            matched.sort(key=lambda t: t.get("view_count") if t.get("view_count") is not None else -1, reverse=True)
        elif "viewCount:asc" in sort_val:
            matched.sort(key=lambda t: t.get("view_count") if t.get("view_count") is not None else 999999)

        page = matched[start : start + size]
        root = ET.Element("MediaContainer", size=str(len(page)), totalSize=str(len(matched)))
        for tr in page:
            self._track_el(root, tr)
        return root


def _build_synthetic_library(prefix: str, *, with_metadata: bool = True) -> tuple[_FakeXmlPlexServer, SimpleNamespace]:
    tracks = []
    rk = 100
    for a_idx in range(1, 5):
        artist_name = f"{prefix} Artist {a_idx}"
        artist_key = str(1000 + a_idx)
        album_name = f"{prefix} Album {a_idx}"
        album_key = str(2000 + a_idx)
        genre = f"{prefix}Genre{a_idx % 2 + 1}"
        for t_idx in range(1, 5):
            rk += 1
            tracks.append(
                {
                    "rating_key": str(rk),
                    "title": f"{prefix} Song {a_idx}-{t_idx}",
                    "artist": artist_name,
                    "artist_key": artist_key,
                    "album": album_name,
                    "album_key": album_key,
                    "added_at": 1700000000 + rk,
                    "user_rating": (9.0 if t_idx == 1 else 4.0) if with_metadata else None,
                    "view_count": (t_idx - 1) * 3 if with_metadata else None,
                    "genres": [genre],
                    "moods": (["Chill", "Ambient"] if (a_idx == 1 and t_idx <= 2) else ["Energetic"]) if with_metadata else [],
                    "year": 2000 + a_idx,
                }
            )
    server = _FakeXmlPlexServer(
        server_id=f"srv-{prefix}",
        tracks=tracks,
        genres=[f"{prefix}Genre1", f"{prefix}Genre2"],
        moods=(["Chill", "Ambient", "Energetic"] if with_metadata else []),
    )
    section = MusicSection(server, ET.fromstring('<Directory key="7" title="Synthetic Music" type="artist"/>'))
    plex = SimpleNamespace(
        server=server,
        library=section,
        artists=section.searchArtists(),
        catalog={
            "genres": [f"{prefix}Genre1", f"{prefix}Genre2"],
            "moods": (["Chill", "Ambient", "Energetic"] if with_metadata else []),
        },
    )
    return server, plex


def test_all_builtin_templates_work_across_arbitrary_libraries_without_hardcoding(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    # Confirm music_index.sqlite3 does not exist and is NOT created by scene resolution.
    assert not music_index.database_path().exists()

    for prefix in ("Aurora", "Boreal"):
        _server, plex = _build_synthetic_library(prefix, with_metadata=True)

        # Core priority (no special metadata required)
        r_radio = resolve_scene_selection(plex, "library_shuffle", {"max_tracks": 8})
        assert r_radio.available and len(r_radio.tracks) == 8

        r_album = resolve_scene_selection(plex, "album_radio", {"max_tracks": 50})
        assert r_album.available and len(r_album.tracks) == 4
        assert len({t.parentTitle for t in r_album.tracks}) == 1
        assert [t.title for t in r_album.tracks] == sorted(t.title for t in r_album.tracks)

        r_surprise = resolve_scene_selection(plex, "surprise_me", {"max_tracks": 6})
        assert r_surprise.available and r_surprise.tracks
        assert r_surprise.detail["mode"] in {"artist", "genre"}
        assert r_surprise.detail["picked"]

        # Metadata-dependent templates
        r_new = resolve_scene_selection(plex, "new_music", {"max_tracks": 4})
        assert r_new.available and len(r_new.tracks) == 4
        assert r_new.tracks[0].title == f"{prefix} Song 4-4"

        r_fav = resolve_scene_selection(plex, "favorites", {"max_tracks": 10, "min_rating": 8.0})
        assert r_fav.available and len(r_fav.tracks) == 4
        assert all(float(t.userRating) >= 8.0 for t in r_fav.tracks)

        r_classics = resolve_scene_selection(plex, "classics", {"max_tracks": 10, "min_plays": 3})
        assert r_classics.available and len(r_classics.tracks) == 10
        assert all(int(t.viewCount) >= 3 for t in r_classics.tracks)

        r_disc = resolve_scene_selection(plex, "discovery", {"max_tracks": 8})
        assert r_disc.available and len(r_disc.tracks) == 8
        # Diversified across all 4 synthetic artists
        assert len({t.grandparentTitle for t in r_disc.tracks}) == 4

        r_deep = resolve_scene_selection(plex, "deep_cuts", {"max_tracks": 8})
        assert r_deep.available and len(r_deep.tracks) == 8

        r_chill = resolve_scene_selection(plex, "chill", {"max_tracks": 8})
        assert r_chill.available and len(r_chill.tracks) == 2
        assert all(t.grandparentTitle == f"{prefix} Artist 1" for t in r_chill.tracks)

    # Smart DJ works optionally with Gemini and validates IDs strictly
    _srv, plex = _build_synthetic_library("Zephyr", with_metadata=True)
    monkeypatch.setattr(
        mix_ai,
        "choose",
        lambda candidates, mode, api_key: [candidates[-1], candidates[0]],
    )
    r_dj = resolve_scene_selection(
        plex,
        "smart_dj",
        {"max_tracks": 5, "vibe": "late night"},
        gemini_api_key="test-gemini-key",
    )
    assert r_dj.available and len(r_dj.tracks) == 2
    assert r_dj.source == "gemini"
    assert not music_index.database_path().exists()


def test_unsupported_or_empty_metadata_never_substitutes_unrelated_music(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    _server, plex = _build_synthetic_library("Sparse", with_metadata=False)

    # Core templates still work
    assert check_template_availability(plex, "radio").available is True
    assert check_template_availability(plex, "album_radio").available is True
    assert check_template_availability(plex, "surprise_me").available is True

    # Metadata/AI templates report unavailable cleanly without substituting random tracks
    for key in ("discovery", "favorites", "classics", "deep_cuts", "chill", "smart_dj"):
        avail = check_template_availability(plex, key, gemini_api_key="")
        assert avail.available is False, f"{key} should be unavailable without metadata/key"
        assert avail.status == "unavailable"
        assert avail.reason

    for sel_type in ("discovery", "favorites", "classics", "deep_cuts", "chill", "smart_dj"):
        res = resolve_scene_selection(plex, sel_type, {"max_tracks": 5}, gemini_api_key="")
        assert res.available is False
        assert res.tracks == []

    # Smart DJ availability check does not invoke Gemini even when key is present
    monkeypatch.setattr(
        mix_ai,
        "choose",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not call Gemini on probe")),
    )
    dj_avail = check_template_availability(plex, "smart_dj", gemini_api_key="configured-key")
    assert dj_avail.available is True


def test_discovery_deep_cuts_and_chill_can_use_optional_music_index(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    server, plex = _build_synthetic_library("Indexed", with_metadata=False)
    music_index.initialize()
    with music_index.connect() as db:
        db.execute(
            "UPDATE scan_state SET server_id=?, library_id=?, status='idle' WHERE id=1",
            (server.machineIdentifier, "7"),
        )
        for tr in server.tracks:
            play_cnt = 0 if tr["title"].endswith("-1") else 5
            db.execute(
                "INSERT INTO tracks(server_id, library_id, rating_key, title, artist, artist_key, album, album_key, year, duration_ms, genres, moods, updated_at, play_count) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    server.machineIdentifier,
                    "7",
                    tr["rating_key"],
                    tr["title"],
                    tr["artist"],
                    tr["artist_key"],
                    tr["album"],
                    tr["album_key"],
                    tr["year"],
                    180000,
                    "[]",
                    '["Chill"]' if tr["artist"] == "Indexed Artist 2" else "[]",
                    "2026-11-29T00:00:00Z",
                    play_cnt,
                ),
            )
            if tr["artist"] == "Indexed Artist 2":
                db.execute(
                    "INSERT INTO track_tags(server_id, library_id, rating_key, kind, tag) VALUES (?,?,?,?,?)",
                    (server.machineIdentifier, "7", tr["rating_key"], "mood", "Chill"),
                )
        db.commit()

    r_disc = resolve_scene_selection(plex, "discovery", {"max_tracks": 4})
    assert r_disc.available and r_disc.source == "music_index" and len(r_disc.tracks) == 4

    r_deep = resolve_scene_selection(plex, "deep_cuts", {"max_tracks": 4})
    assert r_deep.available and r_deep.source == "music_index" and len(r_deep.tracks) == 4

    r_chill = resolve_scene_selection(plex, "chill", {"max_tracks": 4})
    assert r_chill.available and r_chill.source == "music_index" and len(r_chill.tracks) == 4
    assert all(t.grandparentTitle == "Indexed Artist 2" for t in r_chill.tracks)


def _backdrop_speaker(*, app_id: str | None = BACKDROP_APP_ID, is_idle_screen: bool = True):
    group_state = SimpleNamespace(classify=lambda _u: "clear", groups={})
    namespaces = [{"name": "urn:x-cast:com.google.cast.sse"}]
    apps = [] if app_id is None else [{"appId": app_id, "isIdleScreen": is_idle_screen, "namespaces": namespaces}]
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
                app_namespaces=[],
                receiver_controller=SimpleNamespace(
                    update_status=lambda callback_function: callback_function(True, recv_resp)
                ),
            ),
            status=SimpleNamespace(app_id=app_id, is_stand_by=None),
            media_controller=SimpleNamespace(
                namespace=MEDIA_NAMESPACE,
                status=SimpleNamespace(media_session_id=None, player_state="UNKNOWN", content_id=None),
                update_status=lambda callback_function: callback_function(
                    True, {"type": "MEDIA_STATUS", "status": []}
                ),
            ),
        ),
    )


def test_bulk_templates_api_idempotency_overrides_conflicts_and_no_spurious_sync(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(
        json.dumps({"speakers": _speakers(), "artists": ["Alpha"], "genres": ["Ambient"]}),
        encoding="utf-8",
    )
    scheduled: list[float] = []
    monkeypatch.setattr(catalog_sync, "_schedule_push", lambda delay_sec=2.0: scheduled.append(delay_sec))

    _srv, plex = _build_synthetic_library("TestLib", with_metadata=True)
    api = FastAPI()
    api.include_router(scene_router)
    api.state.cast = SimpleNamespace(get_device=lambda _id: _backdrop_speaker())
    api.state.plex = plex
    api.state.settings = SimpleNamespace(gemini_api_key="")

    with TestClient(api) as tc:
        # 1. Existing custom scene ("Plex Radio") stays separate from built-ins
        r_custom = tc.post(
            "/api/scenes",
            json={
                "name": "Custom Station",
                "destination_device_id": "plex-jukebox:cast-11111111",
                "selection_type": "library_shuffle",
            },
        )
        assert r_custom.status_code == 201
        custom_id = r_custom.json()["scene"]["scene_id"]
        assert r_custom.json()["scene"]["scene_kind"] == "custom"
        assert len(scheduled) == 1

        # 2. List templates reports all 10 templates with availability
        r_tpls = tc.get("/api/scenes/templates")
        assert r_tpls.status_code == 200
        body = r_tpls.json()
        assert [t["template_key"] for t in body["templates"]] == list(BUILTIN_TEMPLATE_ORDER)
        by_key = {t["template_key"]: t for t in body["templates"]}
        assert by_key["radio"]["availability"]["available"] is True
        assert by_key["smart_dj"]["availability"]["available"] is False

        # 3. Bulk configure enables radio, album_radio, discovery (with custom override on album_radio)
        bulk_req = {
            "enabled": True,
            "default_destination_device_id": "plex-jukebox:cast-11111111",
            "default_safety_policy": "idle_only",
            "default_dry_run": True,
            "templates": {
                "radio": {"enabled": True},
                "album_radio": {
                    "enabled": True,
                    "destination_device_id": "plex-jukebox:cast-22222222",
                    "safety_policy": "idle_or_plex_owned",
                },
                "discovery": {"enabled": True, "nicknames": ["Discover Music"]},
            },
        }
        r_put1 = tc.put("/api/scenes/templates", json=bulk_req)
        assert r_put1.status_code == 200
        put1 = r_put1.json()
        assert put1["changed"] is True
        assert put1["sync"]["sync_scheduled"] is True
        assert len(scheduled) == 2

        scenes_after_1 = {
            t["template_key"]: t["scene"] for t in put1["templates"] if t["scene"] is not None
        }
        assert set(scenes_after_1) == {"radio", "album_radio", "discovery"}
        radio_id = scenes_after_1["radio"]["scene_id"]
        album_id = scenes_after_1["album_radio"]["scene_id"]
        disc_id = scenes_after_1["discovery"]["scene_id"]
        assert scenes_after_1["album_radio"]["destination_override"] is True
        assert scenes_after_1["album_radio"]["safety_policy"] == "idle_or_plex_owned"

        # 4. Repeated identical PUT is idempotent: no duplicates, same IDs, no extra Request Sync
        r_put2 = tc.put("/api/scenes/templates", json=bulk_req)
        assert r_put2.status_code == 200
        put2 = r_put2.json()
        assert put2["changed"] is False
        assert put2["sync"]["status"] == "unchanged"
        assert len(scheduled) == 2
        scenes_after_2 = {
            t["template_key"]: t["scene"] for t in put2["templates"] if t["scene"] is not None
        }
        assert scenes_after_2["radio"]["scene_id"] == radio_id
        assert scenes_after_2["album_radio"]["scene_id"] == album_id
        assert scenes_after_2["discovery"]["scene_id"] == disc_id

        # 5. Disable & re-enable preserves exact scene_id
        assert tc.put("/api/scenes/templates", json={"templates": {"discovery": {"enabled": False}}}).status_code == 200
        r_reenable = tc.put("/api/scenes/templates", json={"templates": {"discovery": {"enabled": True}}})
        assert r_reenable.status_code == 200
        assert (
            next(t for t in r_reenable.json()["templates"] if t["template_key"] == "discovery")[
                "scene"
            ]["scene_id"]
            == disc_id
        )

        # 6. Changing default destination propagates to non-overridden scenes only
        r_dest = tc.put(
            "/api/scenes/templates",
            json={"default_destination_device_id": "plex-jukebox:cast-22222222"},
        )
        assert r_dest.status_code == 200
        dest_map = {t["template_key"]: t["scene"] for t in r_dest.json()["templates"] if t["scene"]}
        assert dest_map["radio"]["destination_device_id"] == "plex-jukebox:cast-22222222"
        assert dest_map["discovery"]["destination_device_id"] == "plex-jukebox:cast-22222222"
        assert dest_map["album_radio"]["destination_device_id"] == "plex-jukebox:cast-22222222"

        # Switch default back -> album_radio keeps its override; radio follows default
        r_dest_back = tc.put(
            "/api/scenes/templates",
            json={"default_destination_device_id": "plex-jukebox:cast-11111111"},
        )
        dest_map_2 = {
            t["template_key"]: t["scene"] for t in r_dest_back.json()["templates"] if t["scene"]
        }
        assert dest_map_2["radio"]["destination_device_id"] == "plex-jukebox:cast-11111111"
        assert dest_map_2["album_radio"]["destination_device_id"] == "plex-jukebox:cast-22222222"

        # Clear override on album_radio
        r_clear = tc.put(
            "/api/scenes/templates",
            json={"templates": {"album_radio": {"use_default_destination": True}}},
        )
        dest_map_3 = {t["template_key"]: t["scene"] for t in r_clear.json()["templates"] if t["scene"]}
        assert dest_map_3["album_radio"]["destination_device_id"] == "plex-jukebox:cast-11111111"
        assert dest_map_3["album_radio"]["destination_override"] is False

        # 7. Conflict with custom scene name fails atomically without altering existing custom scene
        r_conflict = tc.put(
            "/api/scenes/templates",
            json={"templates": {"surprise_me": {"enabled": True, "name": "Custom Station"}}},
        )
        assert r_conflict.status_code == 400
        custom_list = tc.get("/api/scenes?kind=custom").json()["scenes"]
        assert [s["scene_id"] for s in custom_list] == [custom_id]

        # 8. Dry-run template test endpoint works without touching Cast
        r_test = tc.post("/api/scenes/templates/album_radio/test")
        assert r_test.status_code == 200
        assert r_test.json()["dry_run"] is True
        assert r_test.json()["available"] is True
        assert r_test.json()["track_count"] == 4

        # Unavailable template test returns clean unavailable payload (no substitution)
        r_unavail = tc.post("/api/scenes/templates/smart_dj/test")
        assert r_unavail.status_code == 200
        assert r_unavail.json()["available"] is False
        assert r_unavail.json()["track_count"] == 0

    # 9. Changing Plex library contents in catalog.json must NOT schedule Request Sync
    count_before = len(scheduled)
    cat = catalog_store.load_catalog_data()
    cat["artists"] = ["Brand New Band"]
    cat["genres"] = ["Shoegaze"]
    catalog_store.save_catalog_data(cat, sync_cloud=True)
    assert len(scheduled) == count_before

    # 10. Sanitized cloud catalog strips all local-only keys
    sanitized = catalog_store.sanitize_cloud_catalog(catalog_store.load_catalog_data())
    for item in sanitized["voice_scenes"]:
        for key in LOCAL_ONLY_SCENE_KEYS:
            assert key not in item

    time.sleep(0.01)


def test_global_builtin_disable_sync_status_and_25_scene_cap(monkeypatch, tmp_path, test_settings):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(json.dumps({"speakers": _speakers()}), encoding="utf-8")

    # Small cap registry verifies atomic cap across custom + built-in scenes
    capped = VoiceSceneRegistry(max_synced_scenes=2)
    capped.create_scene(
        name="Custom One",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
    )
    try:
        capped.configure_builtin_templates(
            speakers=_speakers(),
            default_destination_device_id="plex-jukebox:cast-11111111",
            templates={
                "radio": {"enabled": True},
                "album_radio": {"enabled": True},
            },
        )
        raise AssertionError("Expected cap error")
    except ValueError as exc:
        assert "Cannot exceed 2" in str(exc)
    assert len(capped.list_scenes(kind="builtin")) == 0

    # Global disable propagates to SYNC/QUERY/EXECUTE and local executor while leaving custom enabled
    reg = VoiceSceneRegistry()
    custom = reg.create_scene(
        name="Custom Keep",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        dry_run=True,
    )
    bulk = reg.configure_builtin_templates(
        speakers=_speakers(),
        enabled=False,
        default_destination_device_id="plex-jukebox:cast-11111111",
        templates={"discovery": {"enabled": True}},
    )
    disc = bulk["scenes"][0]

    sanitized = catalog_store.sanitize_cloud_catalog({"speakers": _speakers()})
    store = CatalogCloudStore(project_id="test-project", mock=True, allow_memory_fallback=True)
    store.set_linked(True)
    store.put_catalog(sanitized, version=1)
    ps = SimpleNamespace(published=[])

    async def _pub(payload):
        ps.published.append(payload)
        return "m1"

    ps.publish = _pub

    q_resp = asyncio.run(
        handle_smart_home_request(
            {
                "requestId": "q1",
                "inputs": [
                    {
                        "intent": "action.devices.QUERY",
                        "payload": {"devices": [{"id": custom["scene_id"]}, {"id": disc["scene_id"]}]},
                    }
                ],
            },
            test_settings,
            ps,
            catalog_store=store,
        )
    )
    assert q_resp["payload"]["devices"][custom["scene_id"]]["online"] is True
    assert q_resp["payload"]["devices"][disc["scene_id"]]["online"] is False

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
                                    "devices": [{"id": disc["scene_id"]}],
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.ActivateScene",
                                            "params": {"deactivate": False},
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
    assert exec_resp["payload"]["commands"][0]["errorCode"] == "deviceTurnedOff"
    assert ps.published == []

    # Direct local executor also enforces global disable
    _srv, plex = _build_synthetic_library("ExecLib", with_metadata=True)
    executor = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: _backdrop_speaker()),
        plex_provider=lambda: plex,
    )
    res_disabled = executor.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": disc["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="m-global-off",
    )
    assert res_disabled["status"] == "builtin_scenes_disabled"

    # Re-enable globally -> dry-run execution succeeds cleanly without Cast playback
    reg.configure_builtin_templates(speakers=_speakers(), enabled=True)
    res_ready = executor.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": disc["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="m-global-on",
    )
    assert res_ready["status"] == "dry_run_ready"
    assert res_ready["track_count"] > 0

    # Sync result updates scene sync_status
    reg.mark_sync_result(_speakers(), status="succeeded")
    assert reg.get_scene(disc["scene_id"])["sync_status"] == "synced"


def test_per_scene_replacement_policy_protects_external_cast_and_groups(monkeypatch, tmp_path):
    monkeypatch.setattr(catalog_store, "DATA_DIR", tmp_path)
    (tmp_path / "catalog.json").write_text(json.dumps({"speakers": _speakers()}), encoding="utf-8")
    _srv, plex = _build_synthetic_library("PolicyLib", with_metadata=True)

    reg = VoiceSceneRegistry()
    idle_only_scene = reg.create_scene(
        name="Idle Only Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        safety_policy="idle_only",
        dry_run=False,
    )
    replace_plex_scene = reg.create_scene(
        name="Replace Plex Scene",
        destination_device_id="plex-jukebox:cast-11111111",
        selection_type="library_shuffle",
        speakers=_speakers(),
        safety_policy="idle_or_plex_owned",
        dry_run=False,
    )

    def _active_speaker(*, owns: bool, player_state: str = "PLAYING", group_active: bool = False):
        replacements: list = []
        app_id = "CC1AD845"
        session_id = 42 if owns else 99
        content_id = "http://plex.local/track/1" if owns else "https://other.example/stream.mp3"
        media_resp = {
            "type": "MEDIA_STATUS",
            "status": [
                {
                    "mediaSessionId": session_id,
                    "playerState": player_state,
                    "media": {"contentId": content_id},
                }
            ],
        }
        recv_resp = {
            "type": "RECEIVER_STATUS",
            "status": {
                "isStandBy": False,
                "applications": [{"appId": app_id, "namespaces": [{"name": MEDIA_NAMESPACE}]}],
            },
        }
        group_state = SimpleNamespace(
            classify=lambda _u: "active" if group_active else "clear",
            groups={},
        )
        spk = SimpleNamespace(
            lock=threading.RLock(),
            generation=3,
            current=SimpleNamespace(title="Playing") if owns else None,
            queue=deque(),
            pending_load_generation=None,
            expected_content_id="http://plex.local/track/1" if owns else None,
            active_media_session_id=42 if owns else None,
            armed=False,
            replacements=replacements,
            cast_group_state=group_state,
            cast=SimpleNamespace(
                uuid="11111111-0000-0000-0000-000000000001",
                socket_client=SimpleNamespace(
                    is_connected=True,
                    app_namespaces=[MEDIA_NAMESPACE],
                    receiver_controller=SimpleNamespace(
                        update_status=lambda callback_function: callback_function(True, recv_resp)
                    ),
                ),
                status=SimpleNamespace(app_id=app_id, is_stand_by=False),
                media_controller=SimpleNamespace(
                    namespace=MEDIA_NAMESPACE,
                    status=SimpleNamespace(
                        media_session_id=session_id,
                        player_state=player_state,
                        content_id=content_id,
                    ),
                    update_status=lambda callback_function: callback_function(True, media_resp),
                ),
            ),
        )
        spk.replace = lambda tracks, repeat=False: replacements.append((list(tracks), repeat))
        return spk

    # 1. idle_only blocks active Plex playback
    owned_spk = _active_speaker(owns=True, player_state="PLAYING")
    ex_idle = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: owned_spk),
        plex_provider=lambda: plex,
    )
    res1 = ex_idle.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": idle_only_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-1",
    )
    assert res1["status"] == "skipped_plex_active"
    assert owned_spk.replacements == []

    # 2. idle_or_plex_owned replaces owned active Plex playback
    res2 = ex_idle.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-2",
    )
    assert res2["status"] == "initiated"
    assert len(owned_spk.replacements) == 1

    # 3. idle_or_plex_owned STILL blocks external Cast media
    ext_spk = _active_speaker(owns=False, player_state="PLAYING")
    ex_ext = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: ext_spk),
        plex_provider=lambda: plex,
    )
    res3 = ex_ext.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-3",
    )
    assert res3["status"] == "skipped_other_media_active"
    assert ext_spk.replacements == []

    # 4. idle_or_plex_owned STILL blocks active Cast Group
    grp_spk = _active_speaker(owns=True, player_state="PLAYING", group_active=True)
    ex_grp = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: grp_spk),
        plex_provider=lambda: plex,
    )
    res4 = ex_grp.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-4",
    )
    assert res4["status"] == "skipped_other_media_active"
    assert grp_spk.replacements == []

    # 5. Mid-flight ownership loss under queue_lock aborts with cast_state_changed
    race_spk = _active_speaker(owns=True, player_state="PLAYING")

    def _raced_plex():
        # Simulate external takeover after initial inspector check, before queue_lock verification.
        race_spk.cast.media_controller.status.media_session_id = 777
        race_spk.cast.media_controller.status.content_id = "https://other.example/takeover.mp3"
        return plex

    ex_race = VoiceSceneExecutor(
        registry=reg,
        speakers_provider=_speakers,
        cast=SimpleNamespace(get_device=lambda _id: race_spk),
        plex_provider=_raced_plex,
    )
    res5 = ex_race.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-5",
    )
    assert res5["status"] == "cast_state_changed"
    assert race_spk.replacements == []

    # 6. repeating the same scene does not restart bridge-owned playback
    owned_spk.active_voice_scene_id = replace_plex_scene["scene_id"]
    res6 = ex_idle.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-6",
    )
    assert res6["status"] == "already_playing"
    assert len(owned_spk.replacements) == 1

    # 7. per-scene disable rejects stale cloud command without playback
    reg.update_scene(replace_plex_scene["scene_id"], speakers=_speakers(), enabled=False)
    res7 = ex_idle.execute_pubsub_message(
        {
            "action": "activate_scene",
            "scene_id": replace_plex_scene["scene_id"],
            "device_id": "plex-jukebox:cast-11111111",
        },
        message_id="p-7",
    )
    assert res7["status"] == "scene_disabled"
