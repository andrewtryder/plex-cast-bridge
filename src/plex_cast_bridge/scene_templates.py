"""Generic built-in Voice Scene templates, availability probes, and Plex resolvers."""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from typing import Any, Literal

from . import mix_ai, music_index
from .plex_resolution import tags as plex_tags

log = logging.getLogger(__name__)

_MAX_ARTIST_LEN = 160
_MAX_TRACKS_LIMIT = 50
_MAX_MOOD_TERM_LEN = 60
_MAX_MOOD_TERMS = 20
_MAX_VIBE_LEN = 80
_MIN_ALBUM_TRACKS_DEEP_CUTS = 4

CHILL_MOOD_TERMS: tuple[str, ...] = (
    "chill",
    "relaxed",
    "calm",
    "mellow",
    "laid-back",
    "laid back",
    "ambient",
    "downtempo",
    "peaceful",
    "soothing",
    "soft",
    "quiet",
    "dreamy",
    "serene",
    "easy listening",
    "atmospheric",
)

BUILTIN_TEMPLATE_ORDER: tuple[str, ...] = (
    "radio",
    "album_radio",
    "surprise_me",
    "discovery",
    "new_music",
    "favorites",
    "classics",
    "deep_cuts",
    "chill",
    "smart_dj",
)

BUILTIN_SCENE_TEMPLATES: dict[str, dict[str, Any]] = {
    "radio": {
        "template_key": "radio",
        "default_name": "Plex Radio",
        "selection_type": "library_shuffle",
        "default_params": {"max_tracks": 25},
        "priority": "core",
        "uses_optional_music_index": False,
        "requires_gemini": False,
        "description": "Bounded shuffle across your Plex music library.",
    },
    "album_radio": {
        "template_key": "album_radio",
        "default_name": "Plex Album Radio",
        "selection_type": "album_radio",
        "default_params": {"max_tracks": 50},
        "priority": "core",
        "uses_optional_music_index": False,
        "requires_gemini": False,
        "description": "Randomly selects a complete album from your library and plays it in track order.",
    },
    "surprise_me": {
        "template_key": "surprise_me",
        "default_name": "Plex Surprise Me",
        "selection_type": "surprise_me",
        "default_params": {"max_tracks": 25},
        "priority": "core",
        "uses_optional_music_index": False,
        "requires_gemini": False,
        "description": "Randomly picks an artist or genre from your library for a fresh mix.",
    },
    "discovery": {
        "template_key": "discovery",
        "default_name": "Plex Discovery",
        "selection_type": "discovery",
        "default_params": {"max_tracks": 25},
        "priority": "metadata",
        "uses_optional_music_index": True,
        "requires_gemini": False,
        "description": "Underplayed tracks spread across diverse artists.",
    },
    "new_music": {
        "template_key": "new_music",
        "default_name": "Plex New Music",
        "selection_type": "new_music",
        "default_params": {"max_tracks": 25},
        "priority": "metadata",
        "uses_optional_music_index": False,
        "requires_gemini": False,
        "description": "Recently added tracks from your Plex music library.",
    },
    "favorites": {
        "template_key": "favorites",
        "default_name": "Plex Favorites",
        "selection_type": "favorites",
        "default_params": {"max_tracks": 25, "min_rating": 8.0},
        "priority": "metadata",
        "uses_optional_music_index": False,
        "requires_gemini": False,
        "description": "Verified highly rated tracks from your library.",
    },
    "classics": {
        "template_key": "classics",
        "default_name": "Plex Classics",
        "selection_type": "classics",
        "default_params": {"max_tracks": 25, "min_plays": 2},
        "priority": "metadata",
        "uses_optional_music_index": True,
        "requires_gemini": False,
        "description": "Frequently played tracks based on verified play history.",
    },
    "deep_cuts": {
        "template_key": "deep_cuts",
        "default_name": "Plex Deep Cuts",
        "selection_type": "deep_cuts",
        "default_params": {"max_tracks": 25},
        "priority": "metadata",
        "uses_optional_music_index": True,
        "requires_gemini": False,
        "description": "Lesser-played tracks from multi-track albums.",
    },
    "chill": {
        "template_key": "chill",
        "default_name": "Plex Chill",
        "selection_type": "chill",
        "default_params": {"max_tracks": 25},
        "priority": "metadata",
        "uses_optional_music_index": True,
        "requires_gemini": False,
        "description": "Relaxed tracks matched from your library's mood metadata.",
    },
    "smart_dj": {
        "template_key": "smart_dj",
        "default_name": "Plex Smart DJ",
        "selection_type": "smart_dj",
        "default_params": {"max_tracks": 25},
        "priority": "optional_ai",
        "uses_optional_music_index": False,
        "requires_gemini": True,
        "description": "Optional Gemini-curated mix over bounded local library candidates.",
    },
}

ALL_SELECTION_TYPES: frozenset[str] = frozenset(
    {tpl["selection_type"] for tpl in BUILTIN_SCENE_TEMPLATES.values()} | {"preferred_artist"}
)


@dataclass(frozen=True)
class AvailabilityResult:
    """Read-only readiness check for a built-in Voice Scene template."""

    available: bool
    status: Literal["available", "unavailable"]
    reason: str | None = None
    source: str = "none"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelectionResult:
    """Activation-time resolution result without silent fallback substitution."""

    tracks: list[Any]
    available: bool
    reason: str | None = None
    source: str = "none"
    detail: dict[str, Any] = field(default_factory=dict)


def default_params_for_template(template_key: str) -> dict[str, Any]:
    """Return a copy of the default selection_params for a built-in template."""
    tpl = BUILTIN_SCENE_TEMPLATES.get(template_key)
    if tpl is None:
        raise KeyError(template_key)
    return dict(tpl["default_params"])


def validate_scene_selection(
    selection_type: Any,
    selection_params: Any,
) -> tuple[str, dict[str, Any]]:
    """Validate and normalize selection_type and selection_params."""
    if selection_type not in ALL_SELECTION_TYPES:
        raise ValueError(f"Unsupported selection_type: {selection_type!r}")
    if selection_params is None:
        params: dict[str, Any] = {}
    elif isinstance(selection_params, dict):
        params = dict(selection_params)
    else:
        raise ValueError("selection_params must be a dictionary")

    default_max = 50 if selection_type == "album_radio" else 25
    raw_max = params.get("max_tracks", default_max)
    if (
        isinstance(raw_max, bool)
        or not isinstance(raw_max, int)
        or not 1 <= raw_max <= _MAX_TRACKS_LIMIT
    ):
        raise ValueError(f"max_tracks must be an integer between 1 and {_MAX_TRACKS_LIMIT}")

    if selection_type == "preferred_artist":
        artist = str(params.get("artist") or "").strip()
        if not artist or len(artist) > _MAX_ARTIST_LEN:
            raise ValueError(f"Preferred artist must be 1-{_MAX_ARTIST_LEN} characters")
        return selection_type, {"artist": artist, "max_tracks": raw_max}

    if selection_type == "favorites":
        raw_rating = params.get("min_rating", 8.0)
        if isinstance(raw_rating, bool) or not isinstance(raw_rating, (int, float)):
            raise ValueError("min_rating must be a number between 2.0 and 10.0")
        min_rating = float(raw_rating)
        if not 2.0 <= min_rating <= 10.0:
            raise ValueError("min_rating must be between 2.0 and 10.0")
        return selection_type, {"max_tracks": raw_max, "min_rating": round(min_rating, 2)}

    if selection_type == "classics":
        raw_plays = params.get("min_plays", 2)
        if isinstance(raw_plays, bool) or not isinstance(raw_plays, int) or not 1 <= raw_plays <= 1000:
            raise ValueError("min_plays must be an integer between 1 and 1000")
        return selection_type, {"max_tracks": raw_max, "min_plays": raw_plays}

    if selection_type == "new_music":
        raw_shuffle = params.get("shuffle", False)
        if not isinstance(raw_shuffle, bool):
            raise ValueError("shuffle must be a boolean")
        cleaned = {"max_tracks": raw_max}
        if raw_shuffle:
            cleaned["shuffle"] = True
        return selection_type, cleaned

    if selection_type == "chill":
        cleaned: dict[str, Any] = {"max_tracks": raw_max}
        if "moods" in params and params["moods"] is not None:
            raw_moods = params["moods"]
            if not isinstance(raw_moods, list) or not 1 <= len(raw_moods) <= _MAX_MOOD_TERMS:
                raise ValueError(f"moods must be a list of 1-{_MAX_MOOD_TERMS} strings")
            norm_moods: list[str] = []
            seen: set[str] = set()
            for item in raw_moods:
                if not isinstance(item, str):
                    raise ValueError("Each mood must be a string")
                val = " ".join(item.split())
                if not val or len(val) > _MAX_MOOD_TERM_LEN:
                    raise ValueError(f"Each mood must be 1-{_MAX_MOOD_TERM_LEN} characters")
                key = val.casefold()
                if key not in seen:
                    seen.add(key)
                    norm_moods.append(val)
            cleaned["moods"] = norm_moods
        return selection_type, cleaned

    if selection_type == "smart_dj":
        cleaned_ai: dict[str, Any] = {"max_tracks": raw_max}
        if "vibe" in params and params["vibe"] is not None:
            raw_vibe = params["vibe"]
            if not isinstance(raw_vibe, str):
                raise ValueError("vibe must be a string")
            vibe = mix_ai._safe_text(" ".join(raw_vibe.split()))[:_MAX_VIBE_LEN].strip()
            if vibe:
                cleaned_ai["vibe"] = vibe
        return selection_type, cleaned_ai

    return selection_type, {"max_tracks": raw_max}


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _available_sorts(library: Any, libtype: str) -> set[str] | None:
    fn = getattr(library, "listSorts", None)
    if not callable(fn):
        return None
    try:
        sorts = fn(libtype=libtype)
    except TypeError:
        try:
            sorts = fn(libtype)
        except Exception:
            return None
    except Exception:
        return None
    if sorts is None:
        return None
    keys: set[str] = set()
    for item in sorts:
        key = getattr(item, "key", item)
        if isinstance(key, str) and key.strip():
            keys.add(key.strip().split(".", 1)[-1])
    return keys


def _available_filters(library: Any, libtype: str) -> set[str] | None:
    fn = getattr(library, "listFilters", None)
    if not callable(fn):
        return None
    try:
        filters = fn(libtype=libtype)
    except TypeError:
        try:
            filters = fn(libtype)
        except Exception:
            return None
    except Exception:
        return None
    if filters is None:
        return None
    names: set[str] = set()
    for item in filters:
        name = getattr(item, "filter", getattr(item, "key", item))
        if isinstance(name, str) and name.strip():
            names.add(name.strip().split(".", 1)[-1])
    return names


def _safe_filter_choices(library: Any, field_name: str, libtype: str) -> list[str]:
    fn = getattr(library, "listFilterChoices", None)
    if not callable(fn):
        return []
    try:
        choices = fn(field_name, libtype=libtype)
    except Exception:
        return []
    out: list[str] = []
    for item in choices or ():
        title = getattr(item, "title", None) or getattr(item, "key", None) or str(item)
        if isinstance(title, str) and title.strip():
            out.append(title.strip())
    return out


def _plex_scope_ids(plex: Any) -> tuple[str | None, str | None]:
    server_id = getattr(getattr(plex, "server", None), "machineIdentifier", None)
    library_id = getattr(getattr(plex, "library", None), "key", None)
    s_id = str(server_id).strip() if server_id is not None and str(server_id).strip() else None
    l_id = str(library_id).strip() if library_id is not None and str(library_id).strip() else None
    return s_id, l_id


def _load_indexed_scope(plex: Any) -> tuple[str, str] | None:
    """Return (server_id, library_id) ONLY when music_index.sqlite3 already exists and matches."""
    db_path = music_index.database_path()
    if not db_path.exists():
        return None
    try:
        with music_index.connect() as db:
            row = db.execute("SELECT server_id, library_id FROM scan_state WHERE id=1").fetchone()
            if not row or not row["server_id"] or not row["library_id"]:
                return None
            idx_server = str(row["server_id"])
            idx_library = str(row["library_id"])
            plex_server, plex_library = _plex_scope_ids(plex)
            if plex_server and plex_server != idx_server:
                return None
            if plex_library and plex_library != idx_library:
                return None
            return idx_server, idx_library
    except Exception as exc:
        log.debug("Optional music index unavailable for scene selection: %s", type(exc).__name__)
        return None


def _fetch_plex_track(plex: Any, rating_key: str) -> Any | None:
    key_arg: Any = int(rating_key) if str(rating_key).isdigit() else rating_key
    for target in (getattr(plex, "server", None), getattr(plex, "library", None)):
        fetcher = getattr(target, "fetchItem", None)
        if not callable(fetcher):
            continue
        try:
            item = fetcher(key_arg)
            if item is not None:
                return item
        except Exception:
            continue
    return None


def _resolve_rating_keys_to_tracks(plex: Any, rating_keys: list[str], limit: int) -> list[Any]:
    tracks: list[Any] = []
    seen: set[str] = set()
    for rk in rating_keys:
        rk_str = str(rk)
        if not rk_str or rk_str in seen:
            continue
        item = _fetch_plex_track(plex, rk_str)
        if item is not None:
            seen.add(rk_str)
            tracks.append(item)
            if len(tracks) >= limit:
                break
    return tracks


def _track_identity_key(track: Any, index: int) -> str:
    rk = getattr(track, "ratingKey", None)
    if rk is not None and str(rk).strip():
        return f"rk:{rk}"
    title = getattr(track, "title", None) or ""
    artist = getattr(track, "grandparentTitle", None) or ""
    album = getattr(track, "parentTitle", None) or ""
    if title or artist or album:
        return f"meta:{title}|{artist}|{album}"
    return f"obj:{id(track)}:{index}"


def _dedupe_tracks(tracks: list[Any]) -> list[Any]:
    out: list[Any] = []
    seen: set[str] = set()
    for idx, track in enumerate(tracks):
        key = _track_identity_key(track, idx)
        if key not in seen:
            seen.add(key)
            out.append(track)
    return out


def _artist_bucket_key(track: Any, fallback_idx: int) -> str:
    rk = getattr(track, "grandparentRatingKey", None)
    if rk is not None and str(rk).strip() not in {"", "0"}:
        return f"rk:{str(rk).strip()}"
    title = str(getattr(track, "grandparentTitle", "") or "").strip().casefold()
    if title:
        return f"name:{title}"
    return f"unknown:{fallback_idx}"


def _diversify_by_artist(tracks: list[Any], limit: int) -> list[Any]:
    """Spread underplayed tracks across artists in round-robin passes."""
    buckets: dict[str, list[Any]] = {}
    for idx, track in enumerate(_dedupe_tracks(tracks)):
        buckets.setdefault(_artist_bucket_key(track, idx), []).append(track)
    keys = list(buckets.keys())
    random.shuffle(keys)
    for key, bucket in buckets.items():
        # Preserve ascending play-count order within each artist while shuffling ties.
        tiers: dict[int, list[Any]] = {}
        for tr in bucket:
            cnt = _safe_int(getattr(tr, "viewCount", None))
            tiers.setdefault(cnt if cnt is not None else 0, []).append(tr)
        ordered_bucket: list[Any] = []
        for cnt in sorted(tiers):
            tier_tracks = tiers[cnt]
            random.shuffle(tier_tracks)
            ordered_bucket.extend(tier_tracks)
        buckets[key] = ordered_bucket

    selected: list[Any] = []
    while len(selected) < limit and keys:
        next_keys: list[str] = []
        for key in keys:
            bucket = buckets[key]
            if bucket:
                selected.append(bucket.pop(0))
                if len(selected) >= limit:
                    break
            if bucket:
                next_keys.append(key)
        keys = next_keys
    return selected


def _resolve_library_shuffle(plex: Any, max_tracks: int) -> SelectionResult:
    try:
        tracks = list(plex.library.search(libtype="track", sort="random", maxresults=max_tracks))
    except Exception as exc:
        return SelectionResult([], False, f"Plex library shuffle failed: {type(exc).__name__}", "plex")
    if not tracks:
        return SelectionResult([], False, "Plex music library contains no tracks", "plex")
    return SelectionResult(tracks[:max_tracks], True, None, "plex")


def _list_candidate_albums(plex: Any, limit: int = 12) -> list[Any]:
    sorts = _available_sorts(plex.library, "album")
    if sorts is None or "random" in sorts:
        try:
            albums = list(plex.library.search(libtype="album", sort="random", maxresults=limit))
            if albums:
                return albums
        except Exception:
            pass
    try:
        albums = list(plex.library.search(libtype="album", maxresults=max(limit, 40)))
        if albums:
            return albums
    except Exception:
        pass
    all_fn = getattr(plex.library, "all", None)
    if callable(all_fn):
        try:
            return list(all_fn(libtype="album"))
        except Exception:
            pass
    return []


def _resolve_album_radio(plex: Any, max_tracks: int) -> SelectionResult:
    albums = _list_candidate_albums(plex, limit=12)
    if not albums:
        return SelectionResult([], False, "No albums found in Plex music library", "plex")
    candidates = list(albums)
    random.shuffle(candidates)
    single_track_fallback: tuple[Any, list[Any]] | None = None
    for album in candidates[:12]:
        try:
            tracks = list(album.tracks())
        except Exception:
            continue
        if len(tracks) >= 2:
            return SelectionResult(
                tracks[:max_tracks],
                True,
                None,
                "plex",
                {
                    "album": getattr(album, "title", None) or "",
                    "artist": getattr(album, "parentTitle", None) or "",
                },
            )
        if tracks and single_track_fallback is None:
            single_track_fallback = (album, tracks)
    if single_track_fallback is not None:
        album, tracks = single_track_fallback
        return SelectionResult(
            tracks[:max_tracks],
            True,
            None,
            "plex",
            {
                "album": getattr(album, "title", None) or "",
                "artist": getattr(album, "parentTitle", None) or "",
            },
        )
    return SelectionResult([], False, "No playable album tracks found in Plex music library", "plex")


def _discover_surprise_artists(plex: Any) -> list[Any]:
    cached = list(getattr(plex, "artists", None) or [])
    if cached:
        return cached
    sorts = _available_sorts(plex.library, "artist")
    if sorts is None or "random" in sorts:
        try:
            found = list(plex.library.search(libtype="artist", sort="random", maxresults=12))
            if found:
                return found
        except Exception:
            pass
    try:
        return list(plex.library.search(libtype="artist", maxresults=25))
    except Exception:
        return []


def _discover_surprise_genres(plex: Any) -> list[str]:
    catalog = getattr(plex, "catalog", None) or {}
    if isinstance(catalog, dict) and catalog.get("genres"):
        return [str(g).strip() for g in catalog["genres"] if str(g).strip()]
    for libtype in ("album", "track", "artist"):
        choices = _safe_filter_choices(plex.library, "genre", libtype)
        if choices:
            return choices
    return []


def _tracks_for_genre(plex: Any, genre: str, max_tracks: int) -> list[Any]:
    filters = _available_filters(plex.library, "track")
    if filters is None or "genre" in filters:
        try:
            tracks = list(
                plex.library.search(libtype="track", genre=genre, sort="random", maxresults=max_tracks)
            )
            if tracks:
                return tracks[:max_tracks]
        except Exception:
            pass
    # Fallback via cached/searched albums or artists carrying matching genre tags.
    target = genre.casefold()
    matched_tracks: list[Any] = []
    for artist in _discover_surprise_artists(plex):
        artist_genres = {g.casefold() for g in plex_tags(artist, "genres")}
        if target in artist_genres:
            try:
                matched_tracks.extend(artist.tracks(maxresults=max_tracks))
            except Exception:
                continue
        if len(matched_tracks) >= max_tracks:
            break
    if not matched_tracks:
        for album in _list_candidate_albums(plex, limit=25):
            album_genres = {g.casefold() for g in plex_tags(album, "genres")}
            if target in album_genres:
                try:
                    matched_tracks.extend(album.tracks())
                except Exception:
                    continue
            if len(matched_tracks) >= max_tracks:
                break
    matched_tracks = _dedupe_tracks(matched_tracks)
    random.shuffle(matched_tracks)
    return matched_tracks[:max_tracks]


def _resolve_surprise_me(plex: Any, max_tracks: int) -> SelectionResult:
    artists = _discover_surprise_artists(plex)
    genres = _discover_surprise_genres(plex)
    modes: list[str] = []
    if artists:
        modes.append("artist")
    if genres:
        modes.append("genre")
    if not modes:
        return SelectionResult([], False, "No artists or genres found in Plex music library", "plex")

    random.shuffle(modes)
    for mode in modes:
        if mode == "artist":
            pool = list(artists)
            random.shuffle(pool)
            for artist in pool[:5]:
                try:
                    tracks = list(artist.tracks(maxresults=max_tracks))
                except Exception:
                    continue
                if tracks:
                    random.shuffle(tracks)
                    return SelectionResult(
                        tracks[:max_tracks],
                        True,
                        None,
                        "plex",
                        {"mode": "artist", "picked": getattr(artist, "title", "")},
                    )
        elif mode == "genre":
            pool_g = list(genres)
            random.shuffle(pool_g)
            for genre in pool_g[:5]:
                tracks = _tracks_for_genre(plex, genre, max_tracks)
                if tracks:
                    return SelectionResult(
                        tracks[:max_tracks],
                        True,
                        None,
                        "plex",
                        {"mode": "genre", "picked": genre},
                    )
    return SelectionResult([], False, "No playable artist or genre tracks found in Plex library", "plex")


def _resolve_new_music(plex: Any, max_tracks: int, *, shuffle: bool = False) -> SelectionResult:
    sorts = _available_sorts(plex.library, "track")
    if sorts is not None and "addedAt" not in sorts:
        return SelectionResult([], False, "Plex library does not expose addedAt sorting", "plex")
    tracks: list[Any] = []
    recent_fn = getattr(plex.library, "recentlyAdded", None)
    if callable(recent_fn):
        try:
            tracks = list(recent_fn(maxresults=max_tracks, libtype="track"))
        except Exception as exc:
            return SelectionResult([], False, f"Plex recentlyAdded unavailable: {type(exc).__name__}", "plex")
    else:
        try:
            tracks = list(plex.library.search(libtype="track", sort="addedAt:desc", maxresults=max_tracks))
        except Exception as exc:
            return SelectionResult([], False, f"Plex recentlyAdded unavailable: {type(exc).__name__}", "plex")
    if not tracks:
        return SelectionResult([], False, "No recently added tracks found in Plex library", "plex")
    if shuffle:
        random.shuffle(tracks)
    return SelectionResult(tracks[:max_tracks], True, None, "plex")


def _resolve_favorites(plex: Any, max_tracks: int, *, min_rating: float = 8.0) -> SelectionResult:
    sorts = _available_sorts(plex.library, "track")
    if sorts is not None and "userRating" not in sorts:
        return SelectionResult([], False, "Plex library does not expose userRating sorting", "plex")
    limit = min(max_tracks * 2, 100)
    candidates: list[Any] | None = None
    filters = _available_filters(plex.library, "track")
    if filters is not None and "userRating" in filters:
        try:
            candidates = list(
                plex.library.search(
                    libtype="track",
                    sort="userRating:desc",
                    filters={"track.userRating>>": max(0.0, min_rating - 0.1)},
                    maxresults=limit,
                )
            )
        except Exception:
            candidates = None
    if candidates is None:
        try:
            candidates = list(
                plex.library.search(
                    libtype="track",
                    sort="userRating:desc",
                    maxresults=limit,
                )
            )
        except Exception as exc:
            return SelectionResult([], False, f"Plex favorites lookup failed: {type(exc).__name__}", "plex")

    rated: list[tuple[float, Any]] = []
    for track in _dedupe_tracks(candidates):
        rating = _safe_float(getattr(track, "userRating", None))
        if rating is not None and rating >= min_rating:
            rated.append((rating, track))
    if not rated:
        return SelectionResult(
            [],
            False,
            f"No rated tracks (>= {min_rating:g}/10) found in Plex library",
            "plex",
        )
    # Shuffle within equal rating tiers while preserving descending rating order.
    by_rating: dict[float, list[Any]] = {}
    for rating, track in rated:
        by_rating.setdefault(rating, []).append(track)
    ordered: list[Any] = []
    for rating in sorted(by_rating.keys(), reverse=True):
        bucket = by_rating[rating]
        random.shuffle(bucket)
        ordered.extend(bucket)
    return SelectionResult(
        ordered[:max_tracks],
        True,
        None,
        "plex",
        {"min_rating": min_rating},
    )


def _has_plex_play_counts(plex: Any) -> bool:
    sorts = _available_sorts(plex.library, "track")
    if sorts is not None and "viewCount" not in sorts:
        return False
    try:
        top = list(plex.library.search(libtype="track", sort="viewCount:desc", maxresults=1))
    except Exception:
        return False
    if not top:
        return False
    count = _safe_int(getattr(top[0], "viewCount", None))
    return count is not None and count >= 1


def _resolve_classics(plex: Any, max_tracks: int, *, min_plays: int = 2) -> SelectionResult:
    sorts = _available_sorts(plex.library, "track")
    if sorts is None or "viewCount" in sorts:
        try:
            candidates = list(
                plex.library.search(
                    libtype="track",
                    sort="viewCount:desc",
                    maxresults=min(max_tracks * 2, 100),
                )
            )
            played = [
                t
                for t in _dedupe_tracks(candidates)
                if (_safe_int(getattr(t, "viewCount", None)) or 0) >= min_plays
            ]
            if played:
                return SelectionResult(
                    played[:max_tracks],
                    True,
                    None,
                    "plex",
                    {"min_plays": min_plays},
                )
        except Exception:
            pass

    scope = _load_indexed_scope(plex)
    if scope is not None:
        server_id, library_id = scope
        with music_index.connect() as db:
            rows = db.execute(
                "SELECT rating_key FROM tracks "
                "WHERE server_id=? AND library_id=? AND play_count IS NOT NULL AND play_count >= ? "
                "ORDER BY play_count DESC, artist COLLATE NOCASE, rating_key LIMIT ?",
                (server_id, library_id, min_plays, min(max_tracks * 2, 100)),
            ).fetchall()
        tracks = _resolve_rating_keys_to_tracks(plex, [r["rating_key"] for r in rows], max_tracks)
        if tracks:
            return SelectionResult(
                tracks,
                True,
                None,
                "music_index",
                {"min_plays": min_plays},
            )

    return SelectionResult(
        [],
        False,
        f"No frequently played tracks (>= {min_plays} plays) with verified play history found",
        "plex",
    )


def _resolve_discovery(plex: Any, max_tracks: int) -> SelectionResult:
    # Prefer optional music_index when populated with play_count data for this library.
    scope = _load_indexed_scope(plex)
    if scope is not None:
        server_id, library_id = scope
        with music_index.connect() as db:
            has_played = db.execute(
                "SELECT 1 FROM tracks WHERE server_id=? AND library_id=? "
                "AND play_count IS NOT NULL AND play_count >= 1 LIMIT 1",
                (server_id, library_id),
            ).fetchone()
            if has_played is not None:
                rows = db.execute(
                    "SELECT rating_key, artist, play_count FROM tracks "
                    "WHERE server_id=? AND library_id=? AND play_count IS NOT NULL "
                    "ORDER BY play_count ASC, artist COLLATE NOCASE, rating_key LIMIT ?",
                    (server_id, library_id, min(max_tracks * 4, 150)),
                ).fetchall()
                resolved = _resolve_rating_keys_to_tracks(
                    plex, [r["rating_key"] for r in rows], min(max_tracks * 3, 120)
                )
                diversified = _diversify_by_artist(resolved, max_tracks)
                if diversified:
                    return SelectionResult(diversified, True, None, "music_index")

    if not _has_plex_play_counts(plex):
        return SelectionResult(
            [],
            False,
            "Plex play-count metadata is not available for this library yet",
            "plex",
        )

    try:
        candidates = list(
            plex.library.search(
                libtype="track",
                sort="viewCount:asc",
                maxresults=min(max_tracks * 4, 100),
            )
        )
    except Exception as exc:
        return SelectionResult([], False, f"Plex discovery lookup failed: {type(exc).__name__}", "plex")

    with_counts = [
        t for t in _dedupe_tracks(candidates) if _safe_int(getattr(t, "viewCount", None)) is not None
    ]
    diversified = _diversify_by_artist(with_counts, max_tracks)
    if not diversified:
        return SelectionResult([], False, "No underplayed tracks found for discovery", "plex")
    return SelectionResult(diversified, True, None, "plex")


def _resolve_deep_cuts(plex: Any, max_tracks: int) -> SelectionResult:
    scope = _load_indexed_scope(plex)
    if scope is not None:
        server_id, library_id = scope
        with music_index.connect() as db:
            has_played = db.execute(
                "SELECT 1 FROM tracks WHERE server_id=? AND library_id=? "
                "AND play_count IS NOT NULL AND play_count >= 1 LIMIT 1",
                (server_id, library_id),
            ).fetchone()
            if has_played is not None:
                rows = db.execute(
                    """
                    SELECT t.rating_key
                    FROM tracks t
                    JOIN (
                        SELECT album_key
                        FROM tracks
                        WHERE server_id=? AND library_id=? AND COALESCE(album_key, '') != ''
                        GROUP BY album_key
                        HAVING COUNT(*) >= ?
                    ) a ON a.album_key = t.album_key
                    WHERE t.server_id=? AND t.library_id=? AND t.play_count IS NOT NULL
                    ORDER BY t.play_count ASC, t.artist COLLATE NOCASE, t.rating_key
                    LIMIT ?
                    """,
                    (
                        server_id,
                        library_id,
                        _MIN_ALBUM_TRACKS_DEEP_CUTS,
                        server_id,
                        library_id,
                        min(max_tracks * 4, 150),
                    ),
                ).fetchall()
                resolved = _resolve_rating_keys_to_tracks(
                    plex, [r["rating_key"] for r in rows], min(max_tracks * 3, 120)
                )
                diversified = _diversify_by_artist(resolved, max_tracks)
                if diversified:
                    return SelectionResult(diversified, True, None, "music_index")

    if not _has_plex_play_counts(plex):
        return SelectionResult(
            [],
            False,
            "Deep cuts require verified play-count and album metadata",
            "plex",
        )

    try:
        candidates = list(
            plex.library.search(
                libtype="track",
                sort="viewCount:asc",
                maxresults=min(max_tracks * 4, 100),
            )
        )
    except Exception as exc:
        return SelectionResult([], False, f"Plex deep cuts lookup failed: {type(exc).__name__}", "plex")

    album_tracks: list[Any] = []
    for track in _dedupe_tracks(candidates):
        count = _safe_int(getattr(track, "viewCount", None))
        has_album = bool(
            str(getattr(track, "parentTitle", "") or "").strip()
            or getattr(track, "parentRatingKey", None) is not None
        )
        parent_leaf_count = _safe_int(getattr(track, "parentLeafCount", None))
        if count is None or not has_album:
            continue
        if parent_leaf_count is not None and parent_leaf_count < _MIN_ALBUM_TRACKS_DEEP_CUTS:
            continue
        album_tracks.append(track)

    diversified = _diversify_by_artist(album_tracks, max_tracks)
    if not diversified:
        return SelectionResult(
            [],
            False,
            "Deep cuts require verified play-count and multi-track album metadata",
            "plex",
        )
    return SelectionResult(diversified, True, None, "plex")


def _discover_library_moods(plex: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Return (casefold -> canonical mood title) from Plex and optional index."""
    plex_moods: dict[str, str] = {}
    catalog = getattr(plex, "catalog", None) or {}
    if isinstance(catalog, dict):
        for m in catalog.get("moods") or ():
            val = str(m).strip()
            if val:
                plex_moods.setdefault(val.casefold(), val)
    for libtype in ("track", "album", "artist"):
        for choice in _safe_filter_choices(plex.library, "mood", libtype):
            plex_moods.setdefault(choice.casefold(), choice)

    index_moods: dict[str, str] = {}
    scope = _load_indexed_scope(plex)
    if scope is not None:
        server_id, library_id = scope
        with music_index.connect() as db:
            rows = db.execute(
                "SELECT DISTINCT tag FROM track_tags WHERE server_id=? AND library_id=? AND kind='mood'",
                (server_id, library_id),
            ).fetchall()
        for row in rows:
            tag = str(row["tag"]).strip()
            if tag:
                index_moods.setdefault(tag.casefold(), tag)
    return plex_moods, index_moods


def _match_mood_terms(available: dict[str, str], target_terms: tuple[str, ...]) -> list[str]:
    matched: list[str] = []
    targets = tuple(t.casefold() for t in target_terms)
    for key, canonical in available.items():
        if key in targets or any(term in key for term in targets):
            matched.append(canonical)
    return matched


def _resolve_chill(plex: Any, max_tracks: int, *, moods: list[str] | None = None) -> SelectionResult:
    target_terms = tuple(moods) if moods else CHILL_MOOD_TERMS
    plex_moods, index_moods = _discover_library_moods(plex)

    matched_plex = _match_mood_terms(plex_moods, target_terms)
    if matched_plex:
        filters = _available_filters(plex.library, "track")
        tracks: list[Any] = []
        if filters is None or "mood" in filters:
            for mood_name in matched_plex[:5]:
                try:
                    tracks.extend(
                        plex.library.search(
                            libtype="track",
                            mood=mood_name,
                            sort="random",
                            maxresults=max_tracks,
                        )
                    )
                except Exception:
                    continue
        if not tracks:
            target_set = {m.casefold() for m in matched_plex}
            for album in _list_candidate_albums(plex, limit=40):
                if {m.casefold() for m in plex_tags(album, "moods")} & target_set:
                    try:
                        for tr in album.tracks():
                            tr_moods = {m.casefold() for m in plex_tags(tr, "moods")}
                            if not tr_moods or (tr_moods & target_set):
                                tracks.append(tr)
                    except Exception:
                        continue
            for artist in _discover_surprise_artists(plex):
                if {m.casefold() for m in plex_tags(artist, "moods")} & target_set:
                    try:
                        for tr in artist.tracks(maxresults=max_tracks):
                            tr_moods = {m.casefold() for m in plex_tags(tr, "moods")}
                            if not tr_moods or (tr_moods & target_set):
                                tracks.append(tr)
                    except Exception:
                        continue
        tracks = _dedupe_tracks(tracks)
        if tracks:
            random.shuffle(tracks)
            return SelectionResult(
                tracks[:max_tracks],
                True,
                None,
                "plex",
                {"matched_moods": matched_plex[:5]},
            )

    matched_index = _match_mood_terms(index_moods, target_terms)
    scope = _load_indexed_scope(plex) if matched_index else None
    if scope is not None and matched_index:
        server_id, library_id = scope
        placeholders = ",".join("?" for _ in matched_index)
        with music_index.connect() as db:
            rows = db.execute(
                f"SELECT DISTINCT rating_key FROM track_tags "
                f"WHERE server_id=? AND library_id=? AND kind='mood' AND tag IN ({placeholders}) "
                f"LIMIT ?",
                (server_id, library_id, *matched_index, min(max_tracks * 3, 120)),
            ).fetchall()
        keys = [r["rating_key"] for r in rows]
        random.shuffle(keys)
        tracks = _resolve_rating_keys_to_tracks(plex, keys, max_tracks)
        if tracks:
            return SelectionResult(
                tracks,
                True,
                None,
                "music_index",
                {"matched_moods": matched_index[:5]},
            )

    return SelectionResult(
        [],
        False,
        "No supported chill mood metadata found in this Plex library",
        "plex",
    )


def _resolve_smart_dj(
    plex: Any,
    max_tracks: int,
    *,
    gemini_api_key: str | None = None,
    vibe: str | None = None,
) -> SelectionResult:
    api_key = (gemini_api_key or "").strip()
    if not api_key:
        return SelectionResult([], False, "Optional Gemini API key is not configured", "gemini")

    pool_size = min(mix_ai.MAX_CANDIDATES, max(max_tracks * 2, 30))
    try:
        candidates = list(plex.library.search(libtype="track", sort="random", maxresults=pool_size))
    except Exception as exc:
        return SelectionResult([], False, f"Plex candidate fetch failed: {type(exc).__name__}", "plex")

    by_id: dict[str, Any] = {}
    candidate_dicts: list[dict[str, Any]] = []
    for track in _dedupe_tracks(candidates):
        rk = getattr(track, "ratingKey", None)
        if rk is None or not str(rk).strip():
            continue
        rk_str = str(rk).strip()
        by_id[rk_str] = track
        candidate_dicts.append(
            {
                "rating_key": rk_str,
                "title": getattr(track, "title", "") or "",
                "artist": getattr(track, "grandparentTitle", "") or "",
                "album": getattr(track, "parentTitle", "") or "",
                "year": _safe_int(getattr(track, "year", None)),
                "play_count": _safe_int(getattr(track, "viewCount", None)),
            }
        )
        if len(candidate_dicts) >= mix_ai.MAX_CANDIDATES:
            break

    if not candidate_dicts:
        return SelectionResult([], False, "No indexed Plex track candidates available for Smart DJ", "plex")

    try:
        chosen = mix_ai.choose(candidate_dicts, mode="mood", api_key=api_key)
    except Exception as exc:
        return SelectionResult(
            [],
            False,
            f"Smart DJ selection failed: {type(exc).__name__}",
            "gemini",
        )

    selected_tracks = [
        by_id[str(item["rating_key"])]
        for item in chosen
        if str(item.get("rating_key")) in by_id
    ][:max_tracks]
    if not selected_tracks:
        return SelectionResult([], False, "Smart DJ returned no playable tracks", "gemini")

    detail = {"vibe": vibe} if vibe else {}
    return SelectionResult(selected_tracks, True, None, "gemini", detail)


def _resolve_preferred_artist(plex: Any, max_tracks: int, *, artist_name: str) -> SelectionResult:
    matches = [
        artist
        for artist in getattr(plex, "artists", ())
        if str(getattr(artist, "title", "")).casefold() == artist_name.casefold()
    ]
    if not artist_name or len(matches) != 1:
        return SelectionResult([], False, "Preferred artist is missing or ambiguous", "plex")
    try:
        tracks = list(matches[0].tracks(maxresults=max_tracks))
    except Exception as exc:
        return SelectionResult([], False, f"Preferred artist lookup failed: {type(exc).__name__}", "plex")
    if not tracks:
        return SelectionResult([], False, "Preferred artist has no playable tracks", "plex")
    random.shuffle(tracks)
    return SelectionResult(tracks[:max_tracks], True, None, "plex", {"artist": matches[0].title})


def resolve_scene_selection(
    plex: Any,
    selection_type: str,
    selection_params: dict[str, Any] | None = None,
    *,
    gemini_api_key: str | None = None,
) -> SelectionResult:
    """Resolve a Voice Scene's tracks at activation time without silent substitution."""
    sel_type, params = validate_scene_selection(selection_type, selection_params)
    if plex is None:
        return SelectionResult([], False, "Plex is not connected", "none")

    max_tracks = int(params["max_tracks"])
    if sel_type == "library_shuffle":
        return _resolve_library_shuffle(plex, max_tracks)
    if sel_type == "album_radio":
        return _resolve_album_radio(plex, max_tracks)
    if sel_type == "surprise_me":
        return _resolve_surprise_me(plex, max_tracks)
    if sel_type == "new_music":
        return _resolve_new_music(plex, max_tracks, shuffle=bool(params.get("shuffle", False)))
    if sel_type == "favorites":
        return _resolve_favorites(plex, max_tracks, min_rating=float(params.get("min_rating", 8.0)))
    if sel_type == "classics":
        return _resolve_classics(plex, max_tracks, min_plays=int(params.get("min_plays", 2)))
    if sel_type == "discovery":
        return _resolve_discovery(plex, max_tracks)
    if sel_type == "deep_cuts":
        return _resolve_deep_cuts(plex, max_tracks)
    if sel_type == "chill":
        return _resolve_chill(plex, max_tracks, moods=params.get("moods"))
    if sel_type == "smart_dj":
        return _resolve_smart_dj(
            plex,
            max_tracks,
            gemini_api_key=gemini_api_key,
            vibe=params.get("vibe"),
        )
    if sel_type == "preferred_artist":
        return _resolve_preferred_artist(plex, max_tracks, artist_name=str(params["artist"]))
    raise ValueError(f"Unsupported selection_type: {selection_type!r}")


def check_template_availability(
    plex: Any,
    template_key: str,
    selection_params: dict[str, Any] | None = None,
    *,
    gemini_api_key: str | None = None,
) -> AvailabilityResult:
    """Probe whether a built-in template can run against the active library."""
    tpl = BUILTIN_SCENE_TEMPLATES.get(template_key)
    if tpl is None:
        raise KeyError(template_key)

    merged_params = dict(tpl["default_params"])
    if selection_params:
        merged_params.update(selection_params)
    sel_type, params = validate_scene_selection(tpl["selection_type"], merged_params)

    if plex is None:
        return AvailabilityResult(False, "unavailable", "Plex is not connected", "none")

    if sel_type == "smart_dj":
        if not (gemini_api_key or "").strip():
            return AvailabilityResult(
                False,
                "unavailable",
                "Optional Gemini API key is not configured",
                "gemini",
            )
        probe = _resolve_library_shuffle(plex, 1)
        if not probe.available:
            return AvailabilityResult(False, "unavailable", probe.reason, probe.source)
        return AvailabilityResult(True, "available", None, "gemini")

    probe_params = dict(params)
    if sel_type in {"library_shuffle", "new_music", "favorites", "classics", "chill"}:
        probe_params["max_tracks"] = min(int(params["max_tracks"]), 5)
    elif sel_type in {"discovery", "deep_cuts"}:
        probe_params["max_tracks"] = min(int(params["max_tracks"]), 10)

    res = resolve_scene_selection(plex, sel_type, probe_params, gemini_api_key=gemini_api_key)
    if not res.available or not res.tracks:
        return AvailabilityResult(
            False,
            "unavailable",
            res.reason or "Selection returned no matching tracks",
            res.source,
            res.detail,
        )
    return AvailabilityResult(True, "available", None, res.source, res.detail)
