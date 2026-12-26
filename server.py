#!/usr/bin/env python3
"""Flask server — Spotify Connect display.

Display: go-librespot's local API is preferred for playback state and controls.
Raspotify's --onevent state file remains as a fallback for older installs.
Track metadata can also be enriched via Spotify client credentials.

Controls: the Pi's touch controls call the local Spotify Connect receiver API.
The legacy Spotify Web API OAuth path is retained only as a fallback.
"""

import atexit
import base64
import concurrent.futures
import copy
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from datetime import date
from functools import wraps
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import ProtocolError, ReadTimeoutError
from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
)

import longplay
from backlight import BacklightController
from collection_routes import register_collection_routes
from vinyl_covers import CoverRefresh
from vinyl_library import SPOTIFY_COVER, load_vinyls, with_grid_covers
from spotify_profiles import (
    AliasCollisionError,
    ProfileLimitError,
    normalize_alias,
    normalize_identifier,
    normalize_profile,
    normalize_store as normalize_profile_store,
    profile_for_alias,
    public_profile,
    reauthorization_deadline,
    remove_profile,
    upsert_profile,
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_REQUEST_BYTES", 64 * 1024))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.environ.get("SPOTIFY_DISPLAY_CONFIG", os.path.join(BASE_DIR, "config.json"))
IDLE_PLAYLISTS_FILE = os.path.join(BASE_DIR, "idle_playlists.json")
RECENT_SPINS_FILE = os.path.join(BASE_DIR, "recently_spun.json")
RADIO_RATINGS_FILE = os.path.join(BASE_DIR, "radio_ratings.json")
IDLE_PLAYLISTS_EXAMPLE_FILE = os.path.join(BASE_DIR, "idle_playlists.example.json")
VINYLS_FILE = os.environ.get("SPOTIFY_DISPLAY_VINYLS", os.path.join(BASE_DIR, "data", "vinyls.json"))
STATE_FILE = os.environ.get("SPOTIFY_STATE_FILE", "/run/spotify-display/spotify-state.json")
LEGACY_STATE_FILE = "/tmp/spotify-state.json"
WLED_STATUS_FILE = os.environ.get("WLED_STATUS_FILE", "/run/spotify-display/wled-status.json")
GO_LIBRESPOT_API_BASE = os.environ.get("GO_LIBRESPOT_API_BASE", "http://127.0.0.1:3678").rstrip("/")
SERVER_PORT = int(os.environ.get("DISPLAY_PORT") or os.environ.get("PORT", "5000"))

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
LIBRARY_SCOPES = (
    "user-read-private",
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-library-read",
    "user-top-read",
)
PLAYBACK_SCOPES = ("user-read-playback-state", "user-modify-playback-state")
# Backwards-compatible names for operators importing this module. OAuth uses
# ``_oauth_scopes`` so playback authority remains opt-in.
SCOPES = " ".join(PLAYBACK_SCOPES)
PLAYLIST_SCOPES = " ".join(LIBRARY_SCOPES)

# Raspotify/librespot events can occasionally be missed during Wi-Fi drops or
# Spotify handoffs. These guards keep an old "playing" event from looking alive
# forever, while still allowing normal long tracks to run from their timestamp.
PAUSED_IDLE_AFTER_SECONDS = 5 * 60
PLAYING_UNKNOWN_DURATION_STALE_SECONDS = 30 * 60
END_OF_TRACK_GRACE_SECONDS = 8
STOPPED_IDLE_EVENTS = {
    "stopped",
    "end_of_track",
    "unavailable",
    "session_disconnected",
    "network_down",
}

# One process-wide session for every outbound call (Spotify API, LRCLIB, the
# go-librespot loopback, WLED probes). The 1s playback monitor hits the
# loopback constantly; pooled keep-alive connections avoid per-call TCP/TLS
# setup and the socket churn that came with it.
_http = requests.Session()
_http_adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16)
_http.mount("http://", _http_adapter)
_http.mount("https://", _http_adapter)


class _SpotifyAdapter(HTTPAdapter):
    """Stop asking Spotify for more until a 429's Retry-After has passed.

    Refused reads get a local 429, which every caller already treats as a
    failed fetch and answers from its last-good data.
    """

    def send(self, request, **kwargs):
        # Hashed so tokens are not kept; app and user tokens back off apart.
        key = hashlib.sha256(str(request.headers.get("Authorization")).encode()).hexdigest()
        if request.method == "GET" and _spotify_blocked.get(key):
            response = requests.Response()
            response.status_code = 429
            response.request, response.url = request, request.url
            response._content, response._content_consumed = b"", True
            return response
        response = super().send(request, **kwargs)
        if response.status_code == 429:
            try:
                wait = int(response.headers.get("Retry-After", ""))
            except ValueError:
                wait = 30
            _spotify_blocked.set(key, True, ttl=max(1, min(wait, 15 * 60)))
        return response


_http.mount(f"{SPOTIFY_API_BASE}/", _SpotifyAdapter(pool_connections=1, pool_maxsize=16))

# LAN probes touch hundreds of hosts; sharing _http would evict its kept-alive
# receiver and Spotify connections.
_wled_http = requests.Session()
_wled_http.trust_env = False
_wled_http.mount("http://", HTTPAdapter(pool_connections=1, pool_maxsize=1))

# ── In-memory caches ────────────────────────────────────────

_client_token = None
_client_token_expiry = 0
CLIENT_TOKEN_RETRY_SECONDS = 30
_client_token_retry_at = 0.0  # time.monotonic(); failures back off until then
_client_token_unreachable = False  # the last failure was an outage, not a refusal
# Per-account access tokens. The three scalar names remain diagnostic mirrors
# for older local tooling; authorization decisions never read them.
_user_tokens = {}
_user_token = None
_user_token_expiry = 0
_user_token_grant_id = None
class BoundedTTLCache:
    """Small thread-safe LRU+TTL cache used for remote metadata.

    The display runs for months at a time, so plain dictionaries keyed by every
    track/album ever seen are not safe.  This intentionally implements only the
    mapping operations used in this module.
    """

    def __init__(self, maxsize, ttl):
        self.maxsize = maxsize
        self.ttl = ttl
        self._items = OrderedDict()
        self._lock = threading.RLock()

    def _purge(self):
        now = time.time()
        expired = [key for key, (deadline, _) in self._items.items() if deadline <= now]
        for key in expired:
            self._items.pop(key, None)

    def set(self, key, value, ttl=None):
        with self._lock:
            self._items.pop(key, None)
            self._items[key] = (time.time() + (self.ttl if ttl is None else ttl), value)
            if len(self._items) > self.maxsize:
                self._purge()
            while len(self._items) > self.maxsize:
                self._items.popitem(last=False)

    def get(self, key, default=None):
        with self._lock:
            item = self._items.pop(key, None)
            if item is None:
                return default
            if item[0] <= time.time():
                return default
            self._items[key] = item
            return item[1]

    def __contains__(self, key):
        marker = object()
        return self.get(key, marker) is not marker

    def __getitem__(self, key):
        marker = object()
        value = self.get(key, marker)
        if value is marker:
            raise KeyError(key)
        return value

    def __setitem__(self, key, value):
        self.set(key, value)

    def clear(self):
        with self._lock:
            self._items.clear()

    def pop(self, key, default=None):
        with self._lock:
            item = self._items.pop(key, None)
            return default if item is None or item[0] <= time.time() else item[1]

    def __len__(self):
        with self._lock:
            self._purge()
            return len(self._items)


_spotify_blocked = BoundedTTLCache(64, 60)
_track_cache = BoundedTTLCache(2048, 12 * 60 * 60)
_playlist_cache = {"loaded_at": 0, "items": []}
_album_cache = BoundedTTLCache(1024, 12 * 60 * 60)
_album_tracks_cache = BoundedTTLCache(512, 12 * 60 * 60)
_uri_image_cache = BoundedTTLCache(1024, 24 * 60 * 60)
_uri_image_failed = BoundedTTLCache(1024, 10 * 60)
_artist_albums_cache = BoundedTTLCache(512, 6 * 60 * 60)
_recent_spins = {"loaded": False, "accounts": {}}  # account id -> newest first
_recent_spins_lock = threading.Lock()
_recent_spins_dirty = False
_recent_spins_flusher_started = False
# Spin writes are batched: in-memory updates land immediately, the SD card
# sees at most one atomic write per interval plus one at shutdown or disconnect.
RECENT_SPINS_FLUSH_INTERVAL_SECONDS = 5 * 60
MAX_RECENT_SPINS = 40
_last_spin_key = None  # (profile epoch, track id) already handled by the monitor
_crate_cache = {"built_at": 0, "payload": None}  # generic/legacy test alias
_crate_caches = {"generic": _crate_cache}
_crate_build_lock = threading.RLock()
_crate_build_condition = threading.Condition(_crate_build_lock)
_crate_building = False
_crate_building_key = None
_account_generation = 0
_profile_generations = {}
LIBRARY_COLLECTION_URI = re.compile(r"spotify:(album|playlist):([A-Za-z0-9_-]{1,128})\Z")
LIBRARY_TRACK_URI = re.compile(r"spotify:track:[A-Za-z0-9_-]{1,128}\Z")
MAX_LIBRARY_TRACKS = 500
# A single bounded pool serves detail reads. No per-tap executor or unbounded
# work queue: stalled public catalog calls can occupy at most four jobs.
_album_detail_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="album-detail")
_album_detail_slots = threading.BoundedSemaphore(4)
ALBUM_DETAIL_TIMEOUT_SECONDS = 8
ALBUM_DETAIL_METADATA_GRACE_SECONDS = 1
_library_queue_lock = threading.Lock()
# Held while Browse sends a command, and by the owner's disconnect, so a
# forgotten account cannot start music. Status reads never take it. Take it
# before the crate, identity and token locks, never while holding one.
_receiver_command_lock = threading.RLock()
LIBRARY_QUEUE_BUDGET_SECONDS = 20
_enrich_inflight = set()
_enrich_last_attempt = BoundedTTLCache(2048, 10 * 60)
_enrich_lock = threading.Lock()

_config_lock = threading.RLock()
# Cache parsing/normalization, not file contents: the Pi can report identical
# timestamps for several same-size writes. Every authorization read compares
# bounded bytes so a changed grant cannot hide behind filesystem metadata.
_config_cache_key = None
_config_cache_value = None
_client_token_lock = threading.Lock()
_user_token_lock = threading.RLock()

_lyrics_cache = BoundedTTLCache(512, 24 * 60 * 60)
_lyrics_failure_times = deque(maxlen=10)
_lyrics_breaker_until = 0.0
_lyrics_lock = threading.Lock()
_lyrics_inflight = set()
# One small Open-Meteo forecast shared by every idle screen; see
# weather_backdrop() for the refresh and stale-serving rules.
_weather_lock = threading.Lock()
_weather_state = {"key": None, "fetched_at": 0.0, "failed_at": 0.0, "fetching": False, "payload": None}
_pairing_tokens = BoundedTTLCache(32, 10 * 60)
# Receipts never contain the bearer URL. A different listener changing the
# epoch while a QR code is visible must not look like a successful sign-in.
_pairing_receipts = BoundedTTLCache(16, 10 * 60)
_kiosk_pairing = {
    "url": None,
    "digest": None,
    "expires_at": 0,
    "profile_epoch": None,
    "profile_kind": None,
}
_pairing_lock = threading.Lock()

# Receiver identities are opaque, process-local observations. Epochs are
# deliberately random rather than sequential so a browser flow from a prior
# service process cannot accidentally bind after restart.
_receiver_identity_lock = threading.RLock()
_receiver_identity = {"alias": None, "epoch": secrets.token_urlsafe(18), "active": False}
# One slow /status reply is routine on a swapping Pi; only continuous failure
# for this long counts as an outage.
RECEIVER_OUTAGE_GRACE_SECONDS = 6
_receiver_failing_since = None  # time.monotonic() of the first failure in a row
_last_household_account_id = None
_legacy_migration_attempts = BoundedTTLCache(32, 5 * 60)
_profile_prune_lock = threading.Lock()
_profile_prune_next = 0.0

_started_at = time.time()
_background_lock = threading.Lock()
_background_started = False
_background_components_started = set()
_backlight_lock = threading.Lock()
_backlight_controller = None
_event_condition = threading.Condition()
_event_monitor_started = False
_event_version = 0
_event_signal = {
    "version": 0,
    "active": False,
    "track_id": None,
    "is_playing": False,
    "is_buffering": False,
    "profile_state": "no_receiver",
    "profile_epoch": _receiver_identity["epoch"],
    "receiver_available": False,
}
_event_streams = {}  # open stream token -> True for the kiosk, oldest first
# Each open stream holds a Waitress thread (serve.sh starts 10). One slot is
# always kept for the kiosk, so other browsers get at most this minus one.
MAX_SSE_CLIENTS = max(1, min(int(os.environ.get("MAX_SSE_CLIENTS", "2")), 8))
# Hard cap on one stream's lifetime: EventSource auto-reconnects, so ending
# the generator guarantees a half-dead socket can never pin a slot forever.
SSE_MAX_LIFETIME_SECONDS = max(60, int(os.environ.get("SSE_MAX_LIFETIME_SECONDS", "600")))

# WLED discovery cache: ip -> {"name": str, "ip": str, "port": int, "last_seen": float}
_wled_devices = {}
_wled_devices_lock = threading.Lock()
WLED_DEVICE_TTL_SECONDS = 120
_wled_scan_condition = threading.Condition()
_wled_scan_state = {
    "demand_until": 0.0,
    "last_started": float("-inf"),
    "running": False,
    "worker_started": False,
}
MAX_CONFIG_BYTES = 1024 * 1024
MAX_RUNTIME_STATE_BYTES = 64 * 1024


class ConfigWriteRefused(RuntimeError):
    """Raised when a write would overwrite an existing unreadable config."""

    def __init__(self, state):
        self.state = state
        super().__init__(f"Configuration is {state}; refusing to replace it")


def _atomic_write_json(path, payload, mode=0o600):
    """Durably replace a JSON file without exposing a partially-written file."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile("w", dir=directory, prefix=".tmp-", delete=False) as tmp:
            temp_path = tmp.name
            json.dump(payload, tmp, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
        temp_path = None
        try:
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            # Some filesystems (notably network shares) cannot fsync directories.
            pass
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass


def _read_config_bytes():
    """Read one bounded snapshot, preserving missing/unreadable semantics."""
    try:
        with open(CONFIG_FILE, "rb") as f:
            raw = f.read(MAX_CONFIG_BYTES + 1)
    except FileNotFoundError:
        return None, {"ok": True, "state": "missing", "writable": True}
    except OSError:
        return None, {"ok": False, "state": "unreadable", "writable": False}
    return raw, None


def _decode_config_bytes(raw, read_status=None):
    """Parse the exact snapshot used by the cache, never a second file read."""
    if raw is None:
        return ({} if read_status["state"] == "missing" else None), read_status
    if len(raw) > MAX_CONFIG_BYTES:
        return None, {"ok": False, "state": "too_large", "writable": False}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, {"ok": False, "state": "malformed", "writable": False}
    if not isinstance(data, dict):
        return None, {"ok": False, "state": "wrong_type", "writable": False}
    return data, {"ok": True, "state": "valid", "writable": True}


def _read_config_file():
    """Return (mapping, status) without ever modifying the source bytes."""
    return _decode_config_bytes(*_read_config_bytes())


def config_status():
    with _config_lock:
        _config, status = _read_config_file()
        return dict(status)


def _normalize_config(config):
    """Return a type-safe copy while preserving unknown forward-compatible keys."""
    normalized = dict(config) if isinstance(config, dict) else {}

    for section_name in ("security", "spotify_session", "spotify_handover", "wled", "backlight", "weather", "radio"):
        if section_name not in normalized:
            continue
        section = normalized[section_name]
        normalized[section_name] = dict(section) if isinstance(section, dict) else {}

    for key in (
        "client_id",
        "client_secret",
        "refresh_token",
        "public_base_url",
        "redirect_uri",
        "owner_token",
        "legacy_web_api_device_id",
    ):
        if key in normalized and not isinstance(normalized[key], str):
            normalized[key] = ""

    security = normalized.get("security", {})
    for key in ("session_secret", "owner_token"):
        if key in security and not isinstance(security[key], str):
            security[key] = ""

    wled = normalized.get("wled", {})
    if "devices" in wled and not isinstance(wled["devices"], list):
        wled["devices"] = []
    for key in ("host", "name"):
        if key in wled and not isinstance(wled[key], str):
            wled[key] = ""
    if "enabled" in wled and not isinstance(wled["enabled"], bool):
        wled["enabled"] = False

    spotify_session = normalized.get("spotify_session", {})
    if "kind" in spotify_session and spotify_session["kind"] not in (
        "guest", "owner", "household"
    ):
        spotify_session["kind"] = "invalid"
    for key in ("connected_at", "expires_at", "authorized_at", "reauthorize_at"):
        value = spotify_session.get(key)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            spotify_session[key] = None

    if (
        "allow_web_api_control_fallback" in normalized
        and not isinstance(normalized["allow_web_api_control_fallback"], bool)
    ):
        normalized["allow_web_api_control_fallback"] = False
    guest_hours = normalized.get("guest_session_hours")
    if guest_hours is not None and (
        isinstance(guest_hours, bool)
        or not isinstance(guest_hours, (int, float))
        or not math.isfinite(float(guest_hours))
    ):
        normalized["guest_session_hours"] = 12
    weather = normalized.get("weather", {})
    for key, limit in (("latitude", 90), ("longitude", 180)):
        value = weather.get(key)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or abs(value) > limit
        ):
            weather.pop(key)
    if "name" in weather and not isinstance(weather["name"], str):
        weather["name"] = ""
    if "enabled" in weather and not isinstance(weather["enabled"], bool):
        weather["enabled"] = True
    if "spotify_profiles" in normalized:
        normalized["spotify_profiles"] = normalize_profile_store(normalized["spotify_profiles"])
    return normalized


def load_config():
    global _config_cache_key, _config_cache_value
    with _config_lock:
        raw, read_status = _read_config_bytes()
        key = (os.fspath(CONFIG_FILE), raw) if raw is not None and len(raw) <= MAX_CONFIG_BYTES else None
        if key is not None and key == _config_cache_key:
            return copy.deepcopy(_config_cache_value)
        config, status = _decode_config_bytes(raw, read_status)
        normalized = _normalize_config(config) if config is not None else {}
        if key is not None and status["ok"]:
            _config_cache_key = key
            _config_cache_value = normalized
        else:
            _config_cache_key = None
            _config_cache_value = None
        return copy.deepcopy(normalized)


def save_config(config):
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    with _config_lock:
        _current, status = _read_config_file()
        if not status["writable"]:
            raise ConfigWriteRefused(status["state"])
        _atomic_write_json(CONFIG_FILE, _normalize_config(config), mode=0o600)


def update_config(mutator):
    """Locked read-modify-write transaction; returns the mutator's result."""
    with _config_lock:
        config, status = _read_config_file()
        if not status["writable"]:
            raise ConfigWriteRefused(status["state"])
        stored = copy.deepcopy(config)
        config = _normalize_config(config)
        result = mutator(config)
        if config != stored or status["state"] != "valid":
            _atomic_write_json(CONFIG_FILE, config, mode=0o600)
        return result


def _same_secret(supplied, expected):
    """Constant-time comparison that also accepts non-ASCII text."""
    return hmac.compare_digest(
        str(supplied).encode("utf-8", "surrogatepass"),
        str(expected).encode("utf-8", "surrogatepass"),
    )


def _profile_store(config=None):
    config = load_config() if config is None else config
    return normalize_profile_store(config.get("spotify_profiles"))


def _profile_by_id(account_id, config=None):
    account_id = normalize_identifier(account_id)
    if not account_id:
        return None
    profile = _profile_store(config)["profiles"].get(account_id)
    return dict(profile) if profile else None


def _oauth_scopes(config=None, profile_kind="household"):
    config = load_config() if config is None else config
    scopes = list(LIBRARY_SCOPES)
    handover = config.get("spotify_handover")
    # Handover only ever moves the household account's own playback.
    if bool(config.get("allow_web_api_control_fallback", False)) or (
        profile_kind == "household"
        and isinstance(handover, dict) and handover.get("account_id")
    ):
        scopes.extend(PLAYBACK_SCOPES)
    return scopes


def _grant_is_expired(profile, now=None):
    """Return whether a retained grant has reached its local cutoff.

    New household grants have no local expiry, but version-1 owner/household
    records could carry one that the previous server enforced. Preserve that
    stricter migration boundary instead of silently widening access.
    """
    profile = normalize_profile(profile)
    if not profile:
        return True
    now = time.time() if now is None else now
    expires_at = profile.get("expires_at")
    return expires_at is not None and now >= expires_at


def _grant_reauthorization_due(profile, now=None):
    """Return whether Spotify's six-calendar-month authorization is due.

    Version-1 profiles have no trustworthy issuance timestamp. Their deadline
    remains unknown until the next explicit authorization; provider
    ``invalid_grant`` still fails closed and removes only that account.
    """
    profile = normalize_profile(profile)
    if not profile:
        return True
    now = time.time() if now is None else now
    reauthorize_at = profile.get("reauthorize_at")
    return reauthorize_at is not None and now >= reauthorize_at


def _last_household_profile(store):
    """The household member who listened last, else the newest household link.

    Owner preference: while the receiver has no session at all, the idle shelf
    keeps the last household user's crates indefinitely instead of reverting
    to House picks. Guest grants never persist this way, and an active but
    unknown listener still gets House picks only.
    """
    last = store["profiles"].get(_last_household_account_id)
    if last and last.get("kind") == "household":
        return dict(last)
    best = None
    for profile in store["profiles"].values():
        if profile.get("kind") != "household":
            continue
        seen = max(
            profile.get("connected_at") or 0,
            profile.get("authorized_at") or 0,
        )
        if best is None or seen > best[1]:
            best = (profile, seen)
    return dict(best[0]) if best else None


def _legacy_grant(config=None):
    """Return the pre-profile grant without ever binding it implicitly."""
    config = load_config() if config is None else config
    refresh_token = config.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        return None
    grant = config.get("spotify_session")
    grant = grant if isinstance(grant, dict) else {}
    kind = (
        grant.get("kind")
        if grant.get("kind") in ("guest", "owner", "household")
        else "owner"
    )
    expires_at = grant.get("expires_at")
    if kind == "guest" and not isinstance(expires_at, (int, float)):
        return None
    return {
        "refresh_token": refresh_token,
        "kind": kind,
        "connected_at": grant.get("connected_at") if isinstance(grant.get("connected_at"), (int, float)) else 0,
        "expires_at": expires_at if isinstance(expires_at, (int, float)) else None,
        "authorized_at": grant.get("authorized_at")
        if isinstance(grant.get("authorized_at"), (int, float)) else None,
        "reauthorize_at": grant.get("reauthorize_at")
        if isinstance(grant.get("reauthorize_at"), (int, float)) else None,
    }


def _get_backlight_controller():
    """Construct the HID controller lazily, without writing during import/tests."""
    global _backlight_controller
    if _backlight_controller is not None:
        return _backlight_controller
    with _backlight_lock:
        if _backlight_controller is None:
            config = load_config()
            section = config.get("backlight") if isinstance(config.get("backlight"), dict) else {}

            def number(name, default, whole=False):
                try:
                    value = float(section.get(name, default))
                    if not math.isfinite(value):
                        raise ValueError
                except (TypeError, ValueError, OverflowError):
                    value = float(default)
                return int(round(value)) if whole else value

            enabled = section.get("enabled", True)
            if not isinstance(enabled, bool):
                enabled = str(enabled).strip().lower() in ("1", "true", "yes", "on")
            safe_section = {
                "enabled": enabled,
                "safe_max_percent": number("safe_max_percent", 80),
                "initial_percent": number("initial_percent", 100, whole=True),
                "idle_percent": number("idle_percent", 10, whole=True),
                "ramp_interval_ms": number("ramp_interval_ms", 150),
                "retry_interval_seconds": number("retry_interval_seconds", 2),
            }
            _backlight_controller = BacklightController.from_application_config({"backlight": safe_section})
        return _backlight_controller


def _configure_session_secret():
    configured = os.environ.get("FLASK_SECRET_KEY")
    if configured:
        app.secret_key = configured
        return

    with _config_lock:
        config, status = _read_config_file()
    if not status["writable"]:
        # Keep serving enough diagnostics to repair the file, but never turn
        # malformed credentials into a fresh partial config on import.
        app.secret_key = secrets.token_urlsafe(48)
        print(f"Configuration is {status['state']}; using an ephemeral session secret")
        return
    config = _normalize_config(config)
    security = config.get("security") if isinstance(config.get("security"), dict) else {}
    configured = security.get("session_secret")
    if not configured:
        configured = secrets.token_urlsafe(48)

        def store_secret(latest):
            latest_security = latest.get("security")
            if not isinstance(latest_security, dict):
                latest_security = {}
            # Another thread/process may have populated it since the first read.
            latest_security.setdefault("session_secret", configured)
            latest["security"] = latest_security

        update_config(store_secret)
        configured = (load_config().get("security") or {}).get("session_secret", configured)
    app.secret_key = configured


def _configure_cookie_security():
    explicit = os.environ.get("SESSION_COOKIE_SECURE")
    if explicit is not None:
        app.config["SESSION_COOKIE_SECURE"] = explicit.lower() in ("1", "true", "yes", "on")
        return
    config = load_config()
    public_url = os.environ.get("PUBLIC_BASE_URL") or config.get("public_base_url") or ""
    # A redirect URI alone says nothing about the origin serving the session
    # cookie. Only the canonical public base (or an explicit override) may
    # enable Secure cookies.
    app.config["SESSION_COOKIE_SECURE"] = str(public_url).lower().startswith("https://")


_configure_session_secret()
_configure_cookie_security()


HOUSE_COVER_BUDGET_SECONDS = 5


def _oembed_image(uri):
    """Cover from Spotify's public embed data, which needs no API access.

    Covers installs without app credentials, and Spotify's own playlists,
    which newer apps may not read through the Web API.
    """
    match = re.fullmatch(r"spotify:(playlist|album|artist|track):([A-Za-z0-9]{1,64})", uri)
    if not match:
        return ""
    resp = _http.get(
        "https://open.spotify.com/oembed",
        params={"url": f"https://open.spotify.com/{match.group(1)}/{match.group(2)}"},
        timeout=4,
    )
    data = resp.json() if resp.status_code == 200 else {}
    url = data.get("thumbnail_url") if isinstance(data, dict) else None
    parsed = urllib.parse.urlsplit(url) if isinstance(url, str) else None
    if parsed and parsed.scheme == "https" and (parsed.hostname or "").endswith((".scdn.co", ".spotifycdn.com")):
        return url
    return ""


def resolve_uri_image(uri):
    """Best-effort cover art for a spotify:{type}:{id} URI.

    Lets idle_playlists.json entries omit the manual "image" field — the kiosk
    shelf still gets real sleeves. Successes cache for 24 hours; failures back
    off for 10 minutes.
    """
    if uri in _uri_image_cache:
        return _uri_image_cache[uri]
    if time.time() - _uri_image_failed.get(uri, 0) < 600:
        return ""

    parts = uri.split(":")
    if len(parts) != 3:
        return ""
    endpoint = {
        "playlist": f"/playlists/{parts[2]}",
        "album": f"/albums/{parts[2]}",
        "artist": f"/artists/{parts[2]}",
        "track": f"/tracks/{parts[2]}",
    }.get(parts[1])
    if not endpoint:
        return ""

    try:
        url = ""
        token = get_client_token()
        if token:
            resp = _http.get(
                f"{SPOTIFY_API_BASE}{endpoint}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=5,
            )
            if resp.status_code == 200:
                data = resp.json()
                images = data.get("images") or (data.get("album") or {}).get("images") or []
                url = images[0].get("url", "") if images else ""
        url = url or _oembed_image(uri)
        if url:
            _uri_image_cache[uri] = url
        else:
            _uri_image_failed[uri] = time.time()
        return url
    except Exception as e:
        print(f"Cover art resolve failed for {uri}: {e}")
        # Usually no network yet, so look again soon after it returns.
        _uri_image_failed.set(uri, time.time(), ttl=60)
        return ""


def load_idle_playlists():
    """Load configured idle launcher playlists.

    The local idle launcher is deliberately config driven so the display can work
    without requiring guests to authenticate first.
    """
    global _playlist_cache
    if _playlist_cache["items"] and time.time() - _playlist_cache["loaded_at"] < 30:
        return _playlist_cache["items"]

    source = IDLE_PLAYLISTS_FILE if os.path.exists(IDLE_PLAYLISTS_FILE) else IDLE_PLAYLISTS_EXAMPLE_FILE
    try:
        with open(source, "r") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {"playlists": []}
    if not isinstance(data, dict):
        data = {"playlists": []}
    raw_playlists = data.get("playlists")
    if not isinstance(raw_playlists, list):
        raw_playlists = []

    playlists = []
    # The pairing link waits for this list, so covers get a shared time limit.
    # Any left out are looked up on a later load.
    cover_deadline = time.monotonic() + HOUSE_COVER_BUDGET_SECONDS
    for idx, item in enumerate(raw_playlists):
        if not isinstance(item, dict):
            continue
        uri = item.get("uri", "")
        if not isinstance(uri, str) or not uri.startswith("spotify:"):
            continue
        image = item.get("image", "")
        if not isinstance(image, str):
            image = ""
        playlists.append({
            "id": f"house-{idx}",
            "title": item.get("title") if isinstance(item.get("title"), str) else "Playlist",
            "subtitle": item.get("subtitle") if isinstance(item.get("subtitle"), str) else "House pick",
            "uri": uri,
            "image": image or (resolve_uri_image(uri) if time.monotonic() < cover_deadline else ""),
            "accent": item.get("accent") if isinstance(item.get("accent"), str) else "#ffffff",
        })

    _playlist_cache = {"loaded_at": time.time(), "items": playlists}
    return playlists


def get_client_token():
    """Get a Spotify app-level token via client credentials flow.

    This does NOT require a user to log in — only the app's
    client_id and client_secret are needed.
    """
    global _client_token, _client_token_expiry, _client_token_retry_at, _client_token_unreachable

    with _client_token_lock:
        if _client_token and _client_token_expiry > time.time() + 60:
            return _client_token
        if time.monotonic() < _client_token_retry_at:
            return None
        _client_token_unreachable = False

        config = load_config()
        client_id = config.get("client_id", "")
        client_secret = config.get("client_secret", "")
        if not client_id or not client_secret:
            return None

        try:
            resp = _http.post(SPOTIFY_TOKEN_URL, data={
                "grant_type": "client_credentials",
            }, auth=(client_id, client_secret), timeout=5)
            if resp.status_code != 200:
                print(f"Client credentials error: {resp.status_code}")
                _client_token_unreachable = resp.status_code == 429 or resp.status_code >= 500
                return None
            data = resp.json()
            if not isinstance(data, dict):
                return None
            access_token = data.get("access_token")
            if not isinstance(access_token, str) or not access_token:
                return None
            _client_token = access_token
            _client_token_expiry = time.time() + _token_lifetime(data.get("expires_in"))
            return _client_token
        except (requests.RequestException, KeyError, TypeError, ValueError) as e:
            print(f"Client credentials request failed: {e}")
            _client_token_unreachable = isinstance(e, requests.RequestException)
            return None
        finally:
            # Callers queued on this lock must not each repeat a slow failure.
            # A good token is checked first, so this only delays failed ones.
            _client_token_retry_at = time.monotonic() + CLIENT_TOKEN_RETRY_SECONDS


def lookup_track(track_id):
    """Look up track metadata from Spotify using client credentials token.

    Results are cached in memory by track_id to avoid repeated API calls.
    """
    if not track_id:
        return None

    if track_id in _track_cache:
        return _track_cache[track_id]

    token = get_client_token()
    if not token:
        return None

    try:
        resp = _http.get(
            f"{SPOTIFY_API_BASE}/tracks/{track_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        if resp.status_code != 200:
            print(f"Track lookup error for {track_id}: {resp.status_code}")
            if resp.status_code in (400, 404):
                _track_cache.set(track_id, {}, ttl=6 * 60 * 60)
            return None

        data = resp.json()
        track_info = {
            "id": data.get("id", track_id),
            "name": data.get("name", "Unknown Track"),
            "duration_ms": data.get("duration_ms", 0),
            "artists": [{"name": a.get("name", ""), "id": a.get("id", "")} for a in data.get("artists", [])],
            "album": {
                "id": data.get("album", {}).get("id", ""),
                "name": data.get("album", {}).get("name", ""),
                "images": data.get("album", {}).get("images", []),
                # 'single' drives the kiosk's 45 RPM mode; release_date feeds
                # the procedural record label.
                "album_type": data.get("album", {}).get("album_type", ""),
                "release_date": data.get("album", {}).get("release_date", ""),
                "total_tracks": data.get("album", {}).get("total_tracks", 0),
            },
        }
        _track_cache[track_id] = track_info
        return track_info

    except Exception as e:
        print(f"Track lookup failed for {track_id}: {e}")
        return None


def _album_response(album_id, token):
    return _http.get(
        f"{SPOTIFY_API_BASE}/albums/{album_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
        allow_redirects=False,
    )


def lookup_album(album_id):
    """Look up a sanitized catalog album via client credentials.

    Successful results use a bounded 12-hour cache; failures retry after 90s.
    """
    if not isinstance(album_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", album_id):
        return None
    if album_id in _album_cache:
        return _album_cache[album_id]

    token = get_client_token()
    if not token:
        return None

    try:
        resp = _album_response(album_id, token)
        if resp.status_code != 200:
            print(f"Album lookup error for {album_id}: {resp.status_code}")
            _album_cache.set(album_id, {}, ttl=90)
            return None
        data = resp.json()
        if not isinstance(data, dict) or data.get("id", album_id) != album_id:
            return None
        artists = data.get("artists") if isinstance(data.get("artists"), list) else []
        info = {
            "id": album_id,
            "uri": f"spotify:album:{album_id}",
            "title": data.get("name", "")[:500] if isinstance(data.get("name"), str) else "",
            "subtitle": ", ".join(
                artist["name"][:500] for artist in artists[:100]
                if isinstance(artist, dict) and isinstance(artist.get("name"), str)
            )[:1000],
            "image": _first_image_url(data.get("images")),
            "type": "album",
            **_sanitize_album_metadata(data),
        }
        info.update(_verified_grid_image(data, album_id, info["image"]))
        _album_cache[album_id] = info
        return info
    except Exception as e:
        print(f"Album lookup failed for {album_id}: {e}")
        return None


def _sanitize_album_metadata(data):
    """Keep only supplied catalog facts, including the release date's precision."""
    if not isinstance(data, dict):
        return {}
    result = {}
    release = data.get("release_date")
    precision = data.get("release_date_precision")
    formats = {"year": r"\d{4}", "month": r"\d{4}-\d{2}", "day": r"\d{4}-\d{2}-\d{2}"}
    if isinstance(release, str) and isinstance(precision, str) and precision in formats and re.fullmatch(formats[precision], release):
        try:
            # Validate a partial date without claiming a more precise release.
            date.fromisoformat(release + {"year": "-01-01", "month": "-01", "day": ""}[precision])
            result.update(release_date=release, release_date_precision=precision)
        except ValueError:
            pass
    kind = data.get("album_type")
    if kind in ("album", "single", "compilation"):
        result["album_type"] = kind
    total = data.get("total_tracks")
    if isinstance(total, int) and not isinstance(total, bool) and 0 < total <= 10000:
        result["total_tracks"] = total
    # Spotify removed label in Development Mode in 2026. Display it only if
    # this app's actual response still contains a value; never infer one.
    label = data.get("label")
    if isinstance(label, str) and label.strip():
        result["label"] = label.strip()[:500]
    return result


def lookup_album_metadata(album_id, tracks=None):
    """Verified detail facts; running time is included only for a complete list."""
    return _album_metadata_with_tracks(lookup_album(album_id), tracks)


def _album_metadata_with_tracks(album, tracks=None):
    """Combine already-fetched facts and tracks without another network read."""
    metadata = _sanitize_album_metadata(album)
    if isinstance(tracks, list) and len(tracks) == metadata.get("total_tracks"):
        durations = [track.get("duration_ms") for track in tracks if isinstance(track, dict)]
        if len(durations) == len(tracks) and all(
            isinstance(duration, int) and not isinstance(duration, bool)
            and 0 < duration <= 24 * 60 * 60 * 1000 for duration in durations
        ):
            metadata["duration_ms"] = sum(durations)
    return metadata


def lookup_album_tracks(album_id):
    """Full tracklist for an album via client credentials (no user login).

    Returns a list of {number, disc, name, duration_ms, uri}, ordered as on the
    record. Successful results use a bounded 12-hour cache; a failed lookup
    returns None without caching, so it is never mistaken for an empty record.
    """
    if not album_id:
        return []
    if album_id in _album_tracks_cache:
        return _album_tracks_cache[album_id]

    token = get_client_token()
    if not token:
        return None

    tracks = []
    url = f"{SPOTIFY_API_BASE}/albums/{album_id}/tracks"
    offset = 0
    try:
        # Use our own fixed-origin offsets rather than following the upstream
        # `next` URL with an Authorization header. This keeps the bearer token
        # on api.spotify.com and bounds even a malformed pagination loop.
        for _page in range(10):
            resp = _http.get(
                url,
                params={"limit": 50, "offset": offset},
                headers={"Authorization": f"Bearer {token}"},
                timeout=5,
            )
            if resp.status_code != 200:
                print(f"Album tracks error for {album_id}: {resp.status_code}")
                return None
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                return None
            page_items = data["items"]
            for t in page_items:
                if not isinstance(t, dict):
                    continue
                uri = t.get("uri") if isinstance(t.get("uri"), str) else ""
                if not uri.startswith("spotify:track:"):
                    continue
                tracks.append({
                    "number": t.get("track_number", len(tracks) + 1),
                    "disc": t.get("disc_number", 1),
                    "name": t.get("name", ""),
                    "duration_ms": t.get("duration_ms", 0),
                    "uri": uri,
                })
            next_url = data.get("next")
            if not isinstance(next_url, str) or not next_url or len(page_items) < 50:
                break
            offset += len(page_items)
    except (requests.RequestException, TypeError, ValueError) as e:
        print(f"Album tracks fetch failed for {album_id}: {e}")
        return None

    _album_tracks_cache[album_id] = tracks
    return tracks


def current_album_id():
    """Album id of whatever is playing right now, from the enrichment cache.

    None until the current track's first enrichment lands. Used to scope the
    tracklist + play-track endpoints to the record actually on the platter.
    """
    state = read_playback_state()
    item = (state or {}).get("item") or {}
    direct = (item.get("album") or {}).get("id")
    if direct:
        return direct
    track_id = item.get("id")
    cached = _track_cache.get(track_id) if track_id else None
    return ((cached or {}).get("album") or {}).get("id")


def queue_track_enrichment(track_id):
    """Fetch track/album extras on a background thread.

    /api/now-playing is polled every 2s by both the kiosk and wled_sync, so it
    must never block on Spotify API calls. First sighting of a track queues
    this job; the extras appear in the payload on a later poll once cached.
    """
    now = time.time()
    with _enrich_lock:
        if track_id in _enrich_inflight:
            return
        if now - _enrich_last_attempt.get(track_id, 0) < 60:
            return
        _enrich_last_attempt[track_id] = now
        _enrich_inflight.add(track_id)

    def _job():
        try:
            info = lookup_track(track_id)
            album_id = ((info or {}).get("album") or {}).get("id")
            if album_id and album_id not in _album_cache:
                lookup_album(album_id)
        finally:
            with _enrich_lock:
                _enrich_inflight.discard(track_id)

    threading.Thread(target=_job, daemon=True).start()


def _clean_spin_entries(raw_items):
    items = []
    for entry in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(entry, dict):
            continue
        uri = entry.get("uri")
        if not isinstance(uri, str) or not uri.startswith("spotify:"):
            continue
        safe = dict(entry)
        artist_ids = safe.get("artist_ids")
        safe["artist_ids"] = (
            [artist_id for artist_id in artist_ids if isinstance(artist_id, str) and artist_id]
            if isinstance(artist_ids, list) else []
        )
        items.append(safe)
        if len(items) >= MAX_RECENT_SPINS:
            break
    return items


def _load_recent_spins():
    """Load per-account history. Call with _recent_spins_lock held.

    Files from before profiles hold one unattributed list. It could belong to
    any past listener, so it is ignored and replaced by the next write.
    """
    if _recent_spins["loaded"]:
        return
    try:
        with open(RECENT_SPINS_FILE, "r") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError, OSError):
        data = {}
    raw_accounts = data.get("accounts") if isinstance(data, dict) else None
    accounts = {}
    for account_id, raw_items in (raw_accounts.items() if isinstance(raw_accounts, dict) else ()):
        items = _clean_spin_entries(raw_items)
        if normalize_identifier(account_id) and items:
            accounts[account_id] = items
    _recent_spins["accounts"] = accounts
    _recent_spins["loaded"] = True


def _keeps_spin_history(account_id):
    profile = _profile_by_id(account_id)
    return bool(profile and profile.get("kind") == "household" and not _grant_is_expired(profile))


def record_spin(account_id, item, cached_track):
    """Remember an album this household member played — 'Recently spun'."""
    global _recent_spins_dirty
    cached_album = cached_track.get("album") or {}
    album_id = cached_album.get("id")
    if not album_id:
        return

    album = item.get("album") or {}
    entry = {
        "id": f"spin-{album_id}",
        "uri": f"spotify:album:{album_id}",
        "title": album.get("name") or cached_album.get("name") or "Album",
        "subtitle": ", ".join(a.get("name", "") for a in (item.get("artists") or []) if a.get("name")),
        "image": _first_image_url(album.get("images")) or _first_image_url(cached_album.get("images")),
        "accent": "#d8b96a",
        "type": "album",
        "artist_ids": [a.get("id") for a in (cached_track.get("artists") or []) if a.get("id")],
        "ts": time.time(),
    }

    with _recent_spins_lock:
        # Checked under the lock so a disconnect cannot be followed by a late
        # write that brings the forgotten history back.
        if not _keeps_spin_history(account_id):
            return
        _load_recent_spins()
        previous = _recent_spins["accounts"].get(account_id, [])
        if previous and previous[0].get("uri") == entry["uri"]:
            return
        items = [entry] + [e for e in previous if e.get("uri") != entry["uri"]]
        _recent_spins["accounts"][account_id] = items[:MAX_RECENT_SPINS]
        _recent_spins_dirty = True
    _ensure_recent_spins_flusher()


def _record_current_spin(state, epoch_before_read):
    """Attribute the playing album to the listener who is playing it.

    The epoch taken before the receiver was read must still be current: that
    proves the state and the selected profile belong to the same listener.
    """
    global _last_spin_key
    if not (state or {}).get("is_playing") or (state.get("source") or {}).get("backend") != "go-librespot":
        return
    item = state.get("item") or {}
    key = (epoch_before_read, item.get("id"))
    if key == _last_spin_key:
        return
    context = _receiver_context()
    if context["profile_epoch"] != epoch_before_read:
        return
    if context.get("receiver_alias") and context.get("account_id"):
        cached = _track_cache.get(item.get("id"))
        if cached is None:
            return  # the now-playing poll is still fetching metadata; try again
        record_spin(context["account_id"], item, cached)
    _last_spin_key = key


def _forget_spins(account_id):
    """Drop one account's history from memory and disk when its link goes."""
    global _recent_spins_dirty
    with _recent_spins_lock:
        _load_recent_spins()
        if _recent_spins["accounts"].pop(account_id, None) is None:
            return
        _recent_spins_dirty = True
    _flush_recent_spins()
    _ensure_recent_spins_flusher()  # retries if that write failed


def _flush_recent_spins():
    """Persist pending spin changes; a failed write stays dirty for retry."""
    global _recent_spins_dirty
    with _recent_spins_lock:
        if not _recent_spins_dirty:
            return
        try:
            _atomic_write_json(RECENT_SPINS_FILE, {"version": 2, "accounts": _recent_spins["accounts"]})
        except OSError as e:
            print(f"Could not persist recent spins: {e}")
            return
        _recent_spins_dirty = False


def _ensure_recent_spins_flusher():
    global _recent_spins_flusher_started
    with _recent_spins_lock:
        if _recent_spins_flusher_started:
            return
        _recent_spins_flusher_started = True

    def flush_loop():
        while True:
            time.sleep(RECENT_SPINS_FLUSH_INTERVAL_SECONDS)
            _flush_recent_spins()

    threading.Thread(target=flush_loop, name="recent-spins-flush", daemon=True).start()


def _install_recent_spins_shutdown_flush():
    """Flush on process exit and on SIGTERM (systemd's stop signal)."""
    atexit.register(_flush_recent_spins)
    try:
        previous = signal.getsignal(signal.SIGTERM)
    except (ValueError, OSError):
        return  # Not the main thread; nothing safe to install.

    def flush_then_forward(signum, frame):
        _flush_recent_spins()
        if callable(previous):
            previous(signum, frame)
        else:
            raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, flush_then_forward)
    except (ValueError, OSError):
        pass


_install_recent_spins_shutdown_flush()


def recent_spin_items(account_id):
    """One linked household account's history; nobody else's, and never a guest's."""
    if not _keeps_spin_history(account_id):
        return []
    with _recent_spins_lock:
        _load_recent_spins()
        return [dict(e) for e in _recent_spins["accounts"].get(account_id, [])]


def _response_object_items(response):
    """Return only object entries from an upstream `{items: [...]}` payload."""
    try:
        payload = response.json()
    except ValueError:
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return []
    return [entry for entry in payload["items"] if isinstance(entry, dict)]


def _first_image_url(images):
    if not isinstance(images, list) or not images or not isinstance(images[0], dict):
        return ""
    url = images[0].get("url")
    return url if isinstance(url, str) else ""


def _grid_image(images):
    """Offer an existing small variant for the 229 px grid. Never derive URLs."""
    options = []
    if isinstance(images, list):
        for image in images:
            if not isinstance(image, dict):
                continue
            w, h, url = image.get("width"), image.get("height"), image.get("url")
            if (type(w) is int and type(h) is int and 229 <= w == h <= 360
                    and isinstance(url, str)
                    and SPOTIFY_COVER.fullmatch(url)):
                options.append((w, url))
    return {"grid_image": min(options)[1]} if options else {}


def _verified_grid_image(data, album_id, original):
    """Do not pair a local pressing with a different edition or replaced cover."""
    if (not isinstance(data, dict) or data.get("id") != album_id
            or data.get("uri", f"spotify:album:{album_id}") != f"spotify:album:{album_id}"
            or not isinstance(original, str) or not SPOTIFY_COVER.fullmatch(original)):
        return {}
    images = data.get("images")
    if _first_image_url(images) != original:
        return {}
    full = images[0]
    w, h = full.get("width"), full.get("height")
    if type(w) is not int or type(h) is not int or not w == h > 360:
        return {}
    variant = _grid_image(images)
    return variant if variant.get("grid_image") != original else {}


def _token_lifetime(value):
    try:
        if isinstance(value, bool):
            raise ValueError
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        seconds = 3600
    return max(60, min(86400, seconds))


def fetch_artist_albums(artist_id, fallback_artist_name=""):
    """Albums by an artist via client credentials — fuels the 'Deeper cuts'
    crate. Stored in a bounded six-hour cache per artist."""
    if not artist_id:
        return []
    if artist_id in _artist_albums_cache:
        return _artist_albums_cache[artist_id]

    token = get_client_token()
    if not token:
        return _FailedFetch() if _client_token_unreachable else []

    try:
        resp = _http.get(
            f"{SPOTIFY_API_BASE}/artists/{artist_id}/albums",
            params={"include_groups": "album", "limit": 10},
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        if resp.status_code != 200:
            # Only a passing fault is a failed fetch; a refusal would otherwise
            # keep the whole crate on its fast retry cycle.
            transient = resp.status_code == 429 or resp.status_code >= 500
            empty = _FailedFetch() if transient else []
            _artist_albums_cache.set(artist_id, empty, ttl=90)
            return empty
        items = []
        for a in _response_object_items(resp):
            images = a.get("images") if isinstance(a.get("images"), list) else []
            artists = a.get("artists") if isinstance(a.get("artists"), list) else []
            artist = ", ".join(
                x.get("name", "") for x in artists
                if isinstance(x, dict) and isinstance(x.get("name"), str)
            ) or fallback_artist_name
            uri = a.get("uri") if isinstance(a.get("uri"), str) else ""
            if not uri.startswith("spotify:album:"):
                continue
            items.append({
                "id": f"deep-{a.get('id', '')}",
                "uri": uri,
                "title": a.get("name") if isinstance(a.get("name"), str) else "Album",
                "subtitle": artist,
                "image": _first_image_url(images),
                **_grid_image(images),
                "accent": "#8a6fd1",
                "type": "album",
            })
        _artist_albums_cache[artist_id] = items
        return items
    except requests.RequestException as e:
        print(f"Artist albums fetch failed for {artist_id}: {e}")
        return _FailedFetch()


def deeper_cut_items(account_id):
    """Discographies of the artists this account recently spun, minus what's
    already in its recent crate."""
    spins = recent_spin_items(account_id)
    seen_albums = {e["uri"] for e in spins}
    artist_ids = []
    for e in spins:
        for aid in e.get("artist_ids") or []:
            if aid and aid not in artist_ids:
                artist_ids.append(aid)
        if len(artist_ids) >= 6:
            break

    # Warm uncached artists in parallel — sequentially this was up to six
    # back-to-back API calls and the main source of slow crate builds.
    results = {}

    def fetch(artist_id):
        results[artist_id] = fetch_artist_albums(artist_id)

    threads = []
    for aid in artist_ids[:6]:
        cached = _artist_albums_cache.get(aid)
        if cached is None:
            threads.append(threading.Thread(target=fetch, args=(aid,), daemon=True))
        else:
            results[aid] = cached
    for t in threads:
        t.start()
    deadline = time.monotonic() + 6
    for t in threads:
        t.join(timeout=max(0, deadline - time.monotonic()))

    found = [results.get(aid, _FailedFetch()) for aid in artist_ids[:6]]
    failed = any(isinstance(albums, _FailedFetch) for albums in found)
    items = []
    for albums in found:
        for album in albums:
            if album["uri"] in seen_albums:
                continue
            seen_albums.add(album["uri"])
            items.append(album)
    return _FailedFetch(items[:24]) if failed else items[:24]


class _FailedFetch(list):
    """An empty (or partial) section caused by a failed upstream read.

    It behaves like the plain list callers already expect, while letting the
    crate tell "Spotify did not answer" apart from "this library is empty".
    """


# Crate sources and the payload sections each one produces, in shelf order.
_CRATE_SOURCE_SECTIONS = {
    "yours": ("made_for_you", "yours"),
    "vinyls": ("vinyls",),
    "saved": ("saved",),
    "rotation": ("rotation",),
    "deeper": ("deeper",),
    "house": ("house",),
}
_CRATE_SECTION_ORDER = ("made_for_you", "vinyls", "yours", "saved", "rotation", "recent", "deeper", "house")
CRATE_FRESH_SECONDS = 120
CRATE_FAILED_RETRY_SECONDS = 30


def _publish_crate_payload(cache, payload):
    """Store a finished build, keeping last-good rows for sources that failed.

    Call with the crate lock held, after the account/generation checks: the
    cache belongs to one profile, so its earlier rows are safe to carry over.
    """
    payload = dict(payload)
    failed = payload.pop("failed_sources", ())
    now = time.time()
    if failed:
        previous = cache.get("payload") or {}
        kept_ids = {
            section_id for source in failed
            for section_id in _CRATE_SOURCE_SECTIONS.get(source, ())
        }
        kept = {
            section["id"]: section for section in previous.get("sections", [])
            if section.get("id") in kept_ids
        }
        if kept:
            merged = {section["id"]: section for section in payload["sections"]}
            merged.update(kept)
            payload["sections"] = sorted(
                merged.values(), key=lambda section: _CRATE_SECTION_ORDER.index(section["id"])
            )
        if "yours" in failed:
            if ("yours" in kept or "made_for_you" in kept) and previous.get("made_for_you"):
                payload["made_for_you"] = previous["made_for_you"]
            else:
                payload["made_for_you"] = {
                    **(payload.get("made_for_you") or {}),
                    "message": "Spotify could not be reached. Your playlists will return shortly.",
                }
        # Try again soon instead of trusting a partial build for the full window.
        now -= CRATE_FRESH_SECONDS - CRATE_FAILED_RETRY_SECONDS
    cache["payload"] = payload
    cache["built_at"] = now
    cache["refresh_requested"] = False
    return payload


def _build_crate_payload(account_id=None, profile_epoch=None):
    """Build a profile-isolated crate, or a non-private generic fallback."""
    if account_id and not _profile_epoch_matches(account_id, profile_epoch):
        return None
    results = {}

    def grab(key, fn):
        try:
            results[key] = fn()
        except Exception as e:
            print(f"Crate section '{key}' failed: {e}")
            results[key] = _FailedFetch()

    sources = [("house", load_idle_playlists), ("vinyls", lambda: load_vinyls(VINYLS_FILE))]
    if account_id:
        sources[:0] = [
            ("yours", lambda: fetch_user_playlists(
                limit=500, account_id=account_id, profile_epoch=profile_epoch
            )),
            ("saved", lambda: fetch_saved_albums(
                limit=50, account_id=account_id, profile_epoch=profile_epoch
            )),
            ("rotation", lambda: fetch_top_albums(
                limit=50, account_id=account_id, profile_epoch=profile_epoch
            )),
            ("deeper", lambda: deeper_cut_items(account_id)),
        ]
    threads = [threading.Thread(target=grab, args=(key, fn)) for key, fn in sources]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 12
    for t in threads:
        t.join(timeout=max(0, deadline - time.monotonic()))

    # A source still running at the deadline has no result, so it failed too.
    failed_sources = [
        key for key, _fn in sources
        if isinstance(results.get(key, _FailedFetch()), _FailedFetch)
    ]

    sections = []
    personal_items, personal_status = _made_for_you_payload(results.get("yours", []), account_id)
    if personal_items:
        sections.append({"id": "made_for_you", "title": "Made for you", "items": personal_items})
    if results.get("vinyls"):
        sections.append({"id": "vinyls", "title": "Vinyls", "items": results["vinyls"]})
    if results.get("yours"):
        sections.append({"id": "yours", "title": "Your playlists", "items": results["yours"]})
    if results.get("saved"):
        sections.append({"id": "saved", "title": "Your albums", "items": results["saved"]})
    if results.get("rotation"):
        sections.append({"id": "rotation", "title": "Your rotation", "items": results["rotation"]})
    spins = [
        {key: value for key, value in entry.items() if key not in ("artist_ids", "ts")}
        for entry in (recent_spin_items(account_id) if account_id else [])
    ]
    if spins:
        sections.append({"id": "recent", "title": "Recently spun", "items": spins})
    if results.get("deeper"):
        sections.append({"id": "deeper", "title": "Deeper cuts", "items": results["deeper"]})
    if results.get("house"):
        sections.append({"id": "house", "title": "House picks", "items": results["house"]})
    payload = {"sections": sections, "made_for_you": personal_status}
    if failed_sources:
        payload["failed_sources"] = failed_sources
    return payload


def _crate_cache_for(cache_key):
    with _crate_build_lock:
        cache = _crate_caches.get(cache_key)
        if cache is None:
            cache = {"built_at": 0, "payload": None}
            _crate_caches[cache_key] = cache
        return cache


def _crate_generation(context):
    account_id = context.get("account_id")
    return _profile_generations.get(account_id, 0) if account_id else _account_generation


def _decorate_crate_payload(payload, context):
    result = dict(payload or {"sections": []})
    result.update(_public_profile_context(context, include_name=True))
    return result


def _crate_context_is_current(context):
    current = _receiver_context()
    return bool(
        hmac.compare_digest(str(current["profile_epoch"]), str(context["profile_epoch"]))
        and current["cache_key"] == context["cache_key"]
        and current["profile_state"] == context["profile_state"]
    )


def _safe_crate_payload(payload, context):
    if not _crate_context_is_current(context):
        return _decorate_crate_payload(
            {"sections": [], "building": True}, _receiver_context()
        )
    result = _decorate_crate_payload(payload, context)
    with _crate_build_lock:
        cache = _crate_caches.get(context["cache_key"], {})
        if cache.get("refresh_requested") or (_crate_building and _crate_building_key == context["cache_key"]):
            result["building"] = True
    return result


def _rebuild_crate_async(context=None):
    """Refresh one profile cache on a background thread, at most one at a time."""
    global _crate_building, _crate_building_key
    context = _maybe_migrate_legacy_profile(context or _receiver_context())
    cache_key = context["cache_key"]
    account_id = context.get("account_id")
    with _crate_build_lock:
        if _crate_building:
            return
        _crate_building = True
        _crate_building_key = cache_key
        build_generation = _crate_generation(context)
        refresh_serial = _crate_cache_for(cache_key).get("refresh_serial", 0)

    def job():
        global _crate_building, _crate_building_key
        payload = None
        try:
            payload = _build_crate_payload(account_id, context["profile_epoch"])
        finally:
            with _crate_build_condition:
                if (
                    payload is not None
                    and build_generation == _crate_generation(context)
                    and _crate_context_is_current(context)
                    and refresh_serial == _crate_cache_for(cache_key).get("refresh_serial", 0)
                ):
                    cache = _crate_cache_for(cache_key)
                    _publish_crate_payload(cache, payload)
                _crate_building = False
                _crate_building_key = None
                _crate_build_condition.notify_all()

    threading.Thread(target=job, daemon=True).start()


def crate_payload(context=None):
    """All browsable music, in sections, for the kiosk crate UI.

    Stale-while-revalidate: a cached payload is always served immediately —
    if it has gone stale, a background rebuild refreshes it for the next
    request. Only a completely cold cache builds synchronously.
    """
    context = _maybe_migrate_legacy_profile(context or _receiver_context())
    cache_key = context["cache_key"]
    account_id = context.get("account_id")
    cache = _crate_cache_for(cache_key)
    now = time.time()
    with _crate_build_lock:
        cached = cache["payload"]
        cached_at = cache["built_at"]
    if cached and now - cached_at < CRATE_FRESH_SECONDS:
        return _safe_crate_payload(cached, context)
    if cached:
        _rebuild_crate_async(context)
        with _crate_build_lock:
            # A fast refresh may already have published before start() returns.
            # Never pair the old rows with a now-cleared building indicator.
            return _safe_crate_payload(cache["payload"] or cached, context)

    global _crate_building, _crate_building_key
    # Do not launch a second cold build while the startup warmer is already
    # fetching the same four Spotify sections.  Wait briefly, then return a
    # valid "building" payload rather than blocking a Flask worker for 12s.
    with _crate_build_condition:
        if _crate_building:
            _crate_build_condition.wait(timeout=3.0)
            if cache["payload"]:
                return _safe_crate_payload(cache["payload"], context)
            return _safe_crate_payload({"sections": [], "building": True}, context)
        # Another cold request can finish after our optimistic cache read but
        # before we claim the global build slot. Re-read while holding the
        # condition lock so we never build again from stale state.
        if cache["payload"]:
            return _safe_crate_payload(cache["payload"], context)
        _crate_building = True
        _crate_building_key = cache_key
        build_generation = _crate_generation(context)
        refresh_serial = cache.get("refresh_serial", 0)

    result = None
    try:
        payload = _build_crate_payload(account_id, context["profile_epoch"])
        with _crate_build_lock:
            if (
                payload is not None
                and build_generation == _crate_generation(context)
                and _crate_context_is_current(context)
                and refresh_serial == cache.get("refresh_serial", 0)
            ):
                payload = _publish_crate_payload(cache, payload)
                result = _safe_crate_payload(payload, context)
            else:
                # Never return or cache library data from the disconnected or
                # replaced account after its generation has been invalidated.
                result = _decorate_crate_payload(
                    {"sections": [], "building": True},
                    _receiver_context(),
                )
    finally:
        with _crate_build_condition:
            _crate_building = False
            _crate_building_key = None
            _crate_build_condition.notify_all()
    return result


def attach_album_extras(state):
    """Merge cached album extras (album_type, release_date, label) into a
    now-playing payload.

    go-librespot's local API doesn't expose these, so they come from the
    client-credentials metadata cache. Missing extras queue a background
    fetch rather than blocking the response.
    """
    item = state.get("item") or {}
    track_id = item.get("id")
    # Podcast episodes and local files are not in the track catalogue.
    if not track_id or not str(item.get("uri") or "spotify:track:").startswith("spotify:track:"):
        return

    cached = _track_cache.get(track_id)
    if cached is None:
        queue_track_enrichment(track_id)
        return

    album = item.setdefault("album", {})
    cached_album = cached.get("album") or {}
    for key in ("album_type", "release_date", "total_tracks"):
        if cached_album.get(key) and not album.get(key):
            album[key] = cached_album[key]

    album_id = cached_album.get("id")
    if album_id:
        album.setdefault("id", album_id)  # lets the kiosk fetch the album's tracklist
        extra = _album_cache.get(album_id)
        if extra is None:
            queue_track_enrichment(track_id)
        elif extra.get("label") and not album.get("label"):
            album["label"] = extra["label"]


def _personal_playlist_kind(item):
    """Recognize Spotify collections from this user's actual library response.

    A display name can be impersonated, so the upstream owner ID must be the
    Spotify account. This never searches public playlists or guesses an ID.
    """
    owner = item.get("owner")
    if not isinstance(owner, dict) or owner.get("id") != "spotify":
        return None
    name = item.get("name")
    if not isinstance(name, str):
        return None
    name = " ".join(name.split()).casefold()
    if name == "discover weekly":
        return "discover_weekly"
    if name == "release radar":
        return "release_radar"
    if re.fullmatch(r"daily mix [1-6]", name) or (name.endswith(" mix") and len(name) > 4):
        return "mix"
    return None


def _made_for_you_payload(playlists, account_id):
    """Small quick-link selection, with an honest account-scoped empty state."""
    kinds = ("discover_weekly", "release_radar", "mix")
    if not account_id:
        return [], {
            "status": "link_required", "missing": list(kinds),
            "message": "Link the live Spotify account to see Discover Weekly, Release Radar and your saved mixes.",
        }
    selected = []
    seen = set()
    for kind in kinds:
        matches = [item for item in playlists if item.get("quick_kind") == kind]
        for item in matches[:6 if kind == "mix" else 1]:
            if item["uri"] not in seen:
                selected.append(dict(item))
                seen.add(item["uri"])
    missing = [kind for kind in kinds if not any(item.get("quick_kind") == kind for item in selected)]
    return selected, {
        "status": "partial" if selected and missing else "ready" if selected else "unavailable",
        "missing": missing,
        "message": (
            "Save Discover Weekly, Release Radar and your favourite Spotify mixes in Spotify, then refresh. "
            "Spotify may not share every personal mix with this display."
        ) if missing else "Your Spotify discoveries and saved mixes, ready to play.",
    }


def fetch_user_playlists(limit=6, account_id=None, profile_epoch=None):
    """Fetch owned/followed playlists for one account, including later pages.

    Spotify has no dedicated API for an account's unfollowed personal mixes.
    Paginate a bounded amount of that account's library instead, retaining
    the epoch guard across every request and never following upstream URLs.
    """
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []
    token = (
        get_user_token()
        if account_id is None
        else get_user_token(account_id, profile_epoch=profile_epoch)
    )
    if not token:
        return _FailedFetch()
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []

    limit = max(1, min(500, int(limit)))
    deadline = time.monotonic() + 10
    playlists = []
    raw_items = []
    failed = False
    offset = 0
    for _page in range(10):
        if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
            return []
        remaining = deadline - time.monotonic()
        if offset >= limit:
            break
        if remaining <= 0:
            failed = True
            break
        page_size = min(50, limit - offset)
        try:
            resp = _http.get(
                f"{SPOTIFY_API_BASE}/me/playlists",
                params={"limit": page_size, "offset": offset},
                headers={"Authorization": f"Bearer {token}"},
                timeout=min(8, remaining),
            )
            if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
                return []
            if resp.status_code != 200:
                print(f"User playlist lookup error: {resp.status_code}")
                failed = True
                break
            data = resp.json()
        except (requests.RequestException, TypeError, ValueError) as e:
            print(f"User playlist lookup failed: {e}")
            failed = True
            break
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            failed = True
            break
        items = data["items"][:page_size]
        raw_items.extend(item for item in items if isinstance(item, dict))
        if not data.get("next") or len(items) < page_size:
            break
        offset += len(items)

    seen = set()
    for idx, item in enumerate(raw_items):
        uri = item.get("uri") if isinstance(item.get("uri"), str) else ""
        if not re.fullmatch(r"spotify:playlist:[A-Za-z0-9_-]{1,128}", uri) or uri in seen:
            continue
        seen.add(uri)
        owner_data = item.get("owner") if isinstance(item.get("owner"), dict) else {}
        owner = owner_data.get("display_name") if isinstance(owner_data.get("display_name"), str) else ""
        images = item.get("images") if isinstance(item.get("images"), list) else []
        playlist = {
            "id": f"user-{idx}",
            "title": item.get("name") if isinstance(item.get("name"), str) else "Playlist",
            "subtitle": owner or "Your playlist",
            "uri": uri,
            "image": _first_image_url(images),
            "accent": "#1db954",
            "source": "user",
        }
        quick_kind = _personal_playlist_kind(item)
        if quick_kind:
            playlist.update(quick_kind=quick_kind, source="made_for_you")
        playlists.append(playlist)
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []
    return _FailedFetch(playlists) if failed else playlists


def fetch_saved_albums(limit=50, account_id=None, profile_epoch=None):
    """The user's saved Spotify albums — needs the user-library-read scope.

    Returns [] quietly until the OAuth token has been re-granted with that
    scope (403 before then), so the crate simply omits the section.
    """
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []
    token = (
        get_user_token()
        if account_id is None
        else get_user_token(account_id, profile_epoch=profile_epoch)
    )
    if not token:
        return _FailedFetch()
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []

    try:
        resp = _http.get(
            f"{SPOTIFY_API_BASE}/me/albums",
            params={"limit": min(50, limit), "offset": 0},
            headers={"Authorization": f"Bearer {token}"},
            timeout=8,
        )
    except requests.RequestException as e:
        print(f"Saved albums lookup failed: {e}")
        return _FailedFetch()

    if resp.status_code == 403:  # the scope isn't granted yet: genuinely empty
        return []
    if resp.status_code != 200:
        print(f"Saved albums lookup error: {resp.status_code}")
        return _FailedFetch()

    albums = []
    for idx, entry in enumerate(_response_object_items(resp)):
        album = entry.get("album") if isinstance(entry.get("album"), dict) else {}
        uri = album.get("uri") if isinstance(album.get("uri"), str) else ""
        if not uri.startswith("spotify:album:"):
            continue
        images = album.get("images") if isinstance(album.get("images"), list) else []
        artists = album.get("artists") if isinstance(album.get("artists"), list) else []
        artist = ", ".join(
            a.get("name", "") for a in artists
            if isinstance(a, dict) and isinstance(a.get("name"), str)
        )
        albums.append({
            "id": f"saved-{idx}",
            "title": album.get("name") if isinstance(album.get("name"), str) else "Album",
            "subtitle": artist,
            "uri": uri,
            "image": _first_image_url(images),
            **_grid_image(images),
            "accent": "#4cb8a4",
            "type": "album",
        })
    return albums


def fetch_top_albums(limit=50, account_id=None, profile_epoch=None):
    """Deduplicated albums from one profile's medium-term top tracks."""
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []
    token = (
        get_user_token()
        if account_id is None
        else get_user_token(account_id, profile_epoch=profile_epoch)
    )
    if not token:
        return _FailedFetch()
    if account_id is not None and not _profile_epoch_matches(account_id, profile_epoch):
        return []
    try:
        response = _http.get(
            f"{SPOTIFY_API_BASE}/me/top/tracks",
            params={"limit": min(50, limit), "offset": 0, "time_range": "medium_term"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=8,
        )
    except requests.RequestException as error:
        print(f"Top tracks lookup failed: {error}")
        return _FailedFetch()
    if response.status_code == 403:  # the scope isn't granted yet: genuinely empty
        return []
    if response.status_code != 200:
        print(f"Top tracks lookup error: {response.status_code}")
        return _FailedFetch()

    albums = []
    seen = set()
    for entry in _response_object_items(response):
        album = entry.get("album") if isinstance(entry.get("album"), dict) else {}
        uri = album.get("uri") if isinstance(album.get("uri"), str) else ""
        if not uri.startswith("spotify:album:") or uri in seen:
            continue
        seen.add(uri)
        images = album.get("images") if isinstance(album.get("images"), list) else []
        artists = album.get("artists") if isinstance(album.get("artists"), list) else []
        artist = ", ".join(
            item.get("name", "") for item in artists
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        albums.append({
            "id": f"rotation-{album.get('id') or len(albums)}",
            "title": album.get("name") if isinstance(album.get("name"), str) else "Album",
            "subtitle": artist,
            "uri": uri,
            "image": _first_image_url(images),
            **_grid_image(images),
            "accent": "#c47bd8",
            "type": "album",
        })
        if len(albums) >= 24:
            break
    return albums


def idle_launcher_payload(include_private=True, account_id=None, profile_epoch=None):
    user_playlists = (
        fetch_user_playlists(account_id=account_id, profile_epoch=profile_epoch)
        if include_private and account_id else []
    )
    house_playlists = load_idle_playlists()
    if user_playlists:
        playlists = (user_playlists + house_playlists)[:6]
        title = "Your playlists"
    else:
        playlists = house_playlists[:6]
        title = "House picks"
    return {"playlists": playlists, "title": title}


def spotify_uri_id(uri):
    if not uri:
        return None
    parts = uri.split(":")
    if len(parts) == 3 and parts[0] == "spotify":
        return parts[2]
    return uri


def _observe_receiver_identity(alias, active=True):
    """Record a trusted go-librespot identity without exposing it to clients."""
    global _receiver_failing_since
    alias = normalize_alias(alias) if active else None
    active = bool(active and alias)
    with _receiver_identity_lock:
        _receiver_failing_since = None
        if (
            _receiver_identity["active"] != active
            or _receiver_identity["alias"] != alias
        ):
            _receiver_identity.update({
                "alias": alias,
                "active": active,
                "epoch": secrets.token_urlsafe(18),
            })
        return dict(_receiver_identity)


def _observe_receiver_failure(alias=None):
    """Hold the last verified identity through a short run of unusable replies.

    A different username in an otherwise malformed reply is still a definitive
    handoff, so the previous listener's profile is dropped at once.
    """
    global _receiver_failing_since
    alias = normalize_alias(alias)
    with _receiver_identity_lock:
        if _receiver_identity["active"]:
            if alias and alias != _receiver_identity["alias"]:
                _observe_receiver_identity(alias)
                return
            now = time.monotonic()
            if _receiver_failing_since is None:
                _receiver_failing_since = now
            if now - _receiver_failing_since < RECEIVER_OUTAGE_GRACE_SECONDS:
                return
        _observe_receiver_identity(None, active=False)


def _receiver_identity_snapshot():
    with _receiver_identity_lock:
        return dict(_receiver_identity)


def _bump_receiver_epoch(expected_epoch=None):
    """Invalidate browser/profile work after a grant mapping changes."""
    with _receiver_identity_lock:
        if expected_epoch is not None and not hmac.compare_digest(
            str(expected_epoch), str(_receiver_identity["epoch"])
        ):
            return None
        _receiver_identity["epoch"] = secrets.token_urlsafe(18)
        return dict(_receiver_identity)


def _receiver_context(config=None):
    global _last_household_account_id
    if config is None:
        config = load_config()
    identity = _receiver_identity_snapshot()
    base = {
        "profile_state": "no_receiver",
        "profile_epoch": identity["epoch"],
        "profile_name": None,
        "reauth_required": False,
        "account_id": None,
        "receiver_alias": None,
        "cache_key": "generic",
        "expired_account_id": None,
        "reauthorize_account_id": None,
    }
    if identity["active"] and identity["alias"]:
        base["profile_state"] = "unlinked"
        base["receiver_alias"] = identity["alias"]
        profile = profile_for_alias(_profile_store(config), identity["alias"])
        if profile and profile.get("kind") == "household":
            _last_household_account_id = profile["account_id"]
    else:
        profile = _last_household_profile(_profile_store(config))
    if not profile:
        return base
    if _grant_is_expired(profile):
        base["expired_account_id"] = profile["account_id"]
        return base
    if _grant_reauthorization_due(profile):
        # Keep the durable alias mapping so a correct reauthorization replaces
        # the same household profile. Private access remains unavailable until
        # then, which makes stale tokens/caches fail closed.
        base["profile_name"] = profile.get("display_name") or None
        base["profile_state"] = "reauth_required"
        base["reauth_required"] = True
        base["reauthorize_account_id"] = profile["account_id"]
        return base
    base.update({
        "profile_state": "linked",
        "profile_name": profile.get("display_name") or None,
        "account_id": profile["account_id"],
        "cache_key": f"profile:{profile['account_id']}",
    })
    return base


def _public_profile_context(context=None, include_name=False):
    context = _receiver_context() if context is None else context
    payload = {
        "profile_state": context["profile_state"],
        "profile_epoch": context["profile_epoch"],
    }
    if include_name:
        payload["profile_name"] = context.get("profile_name")
    return payload


def _profile_epoch_matches(account_id, profile_epoch):
    account_id = normalize_identifier(account_id)
    if not account_id or not isinstance(profile_epoch, str):
        return False
    context = _receiver_context()
    return bool(
        context.get("account_id") == account_id
        and hmac.compare_digest(str(context.get("profile_epoch")), profile_epoch)
    )


def _receiver_binding_matches(binding, refresh=False):
    if not isinstance(binding, dict):
        return False
    if refresh:
        # A slow reply keeps the held identity and epoch; a real change or a
        # sustained outage rotates them, so the comparison below still fails.
        read_go_librespot_state()
    current = _receiver_identity_snapshot()
    alias = normalize_alias(binding.get("receiver_alias"))
    epoch = binding.get("profile_epoch")
    return bool(
        current["active"]
        and isinstance(epoch, str)
        and hmac.compare_digest(str(current["epoch"]), epoch)
        and (alias is None or current["alias"] == alias)
    )


def _profile_changed_response(context=None):
    context = _receiver_context() if context is None else context
    return jsonify({
        "error": "The active Spotify profile changed; refresh the crate",
        "code": "profile_changed",
        **_public_profile_context(context),
    }), 409


def _read_legacy_state_file():
    """Read the runtime state, falling back to the old /tmp path for upgrades."""
    candidates = [STATE_FILE]
    if STATE_FILE != LEGACY_STATE_FILE:
        candidates.append(LEGACY_STATE_FILE)
    last_error = "state_file_missing"
    for path in candidates:
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags)
            try:
                file_stat = os.fstat(fd)
                if (
                    not stat.S_ISREG(file_stat.st_mode)
                    or file_stat.st_size <= 0
                    or file_stat.st_size > MAX_RUNTIME_STATE_BYTES
                ):
                    raise ValueError("runtime state has an invalid size/type")
                with os.fdopen(fd, "rb") as state_file:
                    fd = None
                    raw = state_file.read(MAX_RUNTIME_STATE_BYTES + 1)
                if len(raw) > MAX_RUNTIME_STATE_BYTES:
                    raise ValueError("runtime state is too large")
                data = json.loads(raw.decode("utf-8"))
            finally:
                if fd is not None:
                    os.close(fd)
            if isinstance(data, dict):
                return data, path, None
            last_error = "state_file_invalid"
        except FileNotFoundError:
            continue
        except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError):
            last_error = "state_file_invalid"
    return None, STATE_FILE, last_error


def read_go_librespot_state():
    """Read playback state from go-librespot's local API.

    Returns (available, state). If the API is reachable but there is no active
    session, available is True and state is None, preventing stale fallback data
    from an old Raspotify state file from showing on the display.
    """
    username = None

    def unavailable():
        # Unknown receiver identity is not authorization. Once the short grace
        # runs out this rotates the epoch, so private fetches fail closed.
        _observe_receiver_failure(username)
        return False, None

    try:
        resp = _http.get(f"{GO_LIBRESPOT_API_BASE}/status", timeout=0.8)
    except requests.RequestException:
        return unavailable()

    if resp.status_code == 204:
        _observe_receiver_identity(None, active=False)
        return True, None
    if resp.status_code != 200:
        print(f"go-librespot status error: {resp.status_code}")
        return unavailable()

    try:
        status = resp.json()
    except ValueError:
        return unavailable()
    if not isinstance(status, dict):
        return unavailable()

    username = status.get("username")
    if username is not None and normalize_alias(username) is None:
        return unavailable()

    for flag in ("stopped", "paused", "buffering"):
        if flag in status and not isinstance(status[flag], bool):
            return unavailable()
    if status.get("stopped") is True:
        _observe_receiver_identity(username, active=username is not None)
        return True, None

    track = status.get("track")
    if not isinstance(track, dict) or not track:
        return unavailable()

    def nonnegative_number(value, default=0):
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError
        return int(number)

    uri = track.get("uri", "")
    if not isinstance(uri, str):
        return unavailable()
    track_id = spotify_uri_id(uri)
    artist_names = track.get("artist_names", [])
    if not isinstance(artist_names, list) or any(not isinstance(name, str) for name in artist_names):
        return unavailable()
    artists = [{"name": name} for name in artist_names]
    cover_url = track.get("album_cover_url")
    if cover_url is not None and not isinstance(cover_url, str):
        return unavailable()
    images = [{"url": cover_url}] if cover_url else []
    for text_field in ("name", "album_name"):
        if text_field in track and not isinstance(track[text_field], str):
            return unavailable()
    for text_field in ("device_id", "device_name", "play_origin"):
        if text_field in status and status[text_field] is not None and not isinstance(status[text_field], str):
            return unavailable()

    try:
        duration = nonnegative_number(track.get("duration"))
        position = nonnegative_number(track.get("position"))
        volume_steps = nonnegative_number(status.get("volume_steps"), 100)
        volume = nonnegative_number(status.get("volume"), 0)
        if volume_steps <= 0:
            raise ValueError
        volume_percent = int(round((volume / max(volume_steps, 1)) * 100))
    except (TypeError, ValueError, OverflowError):
        return unavailable()

    _observe_receiver_identity(username, active=username is not None)

    return True, {
        "is_playing": not bool(status.get("paused")) and not bool(status.get("buffering")),
        # Lets the page tell a stalled stream from a deliberate pause.
        "is_buffering": bool(status.get("buffering")) and not bool(status.get("paused")),
        "progress_ms": position,
        "item": {
            "id": track_id,
            "uri": uri,
            "name": track.get("name", "Unknown Track"),
            "duration_ms": duration,
            "artists": artists or [{"name": ""}],
            "album": {
                "name": track.get("album_name", ""),
                "images": images,
            },
        },
        "device": {
            "id": status.get("device_id"),
            "name": status.get("device_name", "Pi Display"),
            "volume_percent": max(0, min(100, volume_percent)),
        },
        "source": {
            "backend": "go-librespot",
            "play_origin": status.get("play_origin"),
        },
    }


def read_raspotify_playback_state():
    """Read the state file written by onevent.sh and merge with cached metadata.

    Returns a dict matching the Spotify /me/player response shape that the
    frontend already expects.
    """
    state, _, _ = _read_legacy_state_file()
    if state is None:
        return None

    track_id = state.get("track_id")
    if not track_id:
        return None

    now = time.time()
    timestamp = state.get("timestamp") or 0
    age = max(0, now - timestamp) if timestamp else float("inf")
    event = state.get("event", "")
    is_playing = bool(state.get("is_playing", False))

    if event in STOPPED_IDLE_EVENTS:
        return None

    # Check for stale state — if no event for 5 minutes and not playing, treat as idle
    if age > PAUSED_IDLE_AFTER_SECONDS and not is_playing:
        return None

    # Look up track metadata
    track_info = lookup_track(track_id)
    if not track_info:
        # Return minimal info without metadata
        track_info = {
            "id": track_id,
            "name": "Loading...",
            "duration_ms": state.get("duration_ms", 0),
            "artists": [{"name": ""}],
            "album": {"name": "", "images": []},
        }

    duration = track_info.get("duration_ms") or state.get("duration_ms", 0)

    # Interpolate position if playing. If the most recent event says "playing"
    # but the timestamp is older than the remaining track duration plus a small
    # grace period, assume the stop/change event was lost and stop the animation.
    position_ms = state.get("position_ms", 0)
    stale_reason = None
    if is_playing and timestamp:
        if duration > 0:
            remaining_ms = max(0, duration - position_ms)
            if age * 1000 > remaining_ms + END_OF_TRACK_GRACE_SECONDS * 1000:
                is_playing = False
                position_ms = duration
                stale_reason = "past_expected_track_end"
        elif age > PLAYING_UNKNOWN_DURATION_STALE_SECONDS:
            is_playing = False
            stale_reason = "playing_state_too_old"

    if is_playing and timestamp:
        elapsed = (now - timestamp) * 1000
        position_ms = int(position_ms + elapsed)
        if duration > 0:
            position_ms = min(position_ms, duration)

    # Build response matching Spotify /me/player shape
    return {
        "is_playing": is_playing,
        "is_buffering": False,
        "progress_ms": position_ms,
        "item": {
            "id": track_info["id"],
            "name": track_info["name"],
            "duration_ms": duration,
            "artists": track_info["artists"],
            "album": track_info["album"],
        },
        "device": {
            "volume_percent": state.get("volume_percent", 50),
        },
        "source": {
            "event": event,
            "age_seconds": None if age == float("inf") else round(age, 1),
            "stale_reason": stale_reason,
        },
    }


def read_playback_state():
    state, _available = read_playback_state_with_availability()
    return state


def read_playback_state_with_availability():
    """Return (state, source_available), distinguishing outage from true idle."""
    go_available, go_state = read_go_librespot_state()
    if go_available:
        return go_state, True
    _raw, _path, state_error = _read_legacy_state_file()
    if state_error:
        return None, False
    return read_raspotify_playback_state(), True


def _granted_scopes(value, fallback=()):
    scopes = value.split() if isinstance(value, str) else list(fallback)
    # Reuse profile normalisation to bound and validate scope strings.
    probe = normalize_profile({
        "account_id": "scope-probe",
        "refresh_token": "scope-probe",
        "kind": "owner",
        "connected_at": 0,
        "expires_at": None,
        "scopes": scopes,
    })
    return probe["scopes"] if probe else []


def _spotify_current_user(access_token):
    try:
        response = _http.get(
            f"{SPOTIFY_API_BASE}/me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=8,
        )
    except requests.RequestException as error:
        print(f"Spotify profile lookup failed: {error}")
        return None
    if response.status_code != 200:
        print(f"Spotify profile lookup error: {response.status_code}")
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    account_id = normalize_identifier(data.get("account_id"))
    receiver_alias = normalize_alias(data.get("id"))
    if not account_id or not receiver_alias:
        return None
    display_name = data.get("display_name")
    return {
        "account_id": account_id,
        "receiver_alias": receiver_alias,
        "display_name": display_name if isinstance(display_name, str) else "",
    }


def _check_guest_link(existing):
    if existing and existing.get("kind") == "household":
        raise ReceiverIdentityError(
            "This library is already linked. Ask your guest to play on Pi Display from their own Spotify account first.",
            code="household_linked",
        )


def _publish_profile(store, profile, receiver_alias):
    # Enforce against the latest store inside the write transaction as well as
    # when creating a link. A previously issued code can still be in flight.
    if profile["kind"] == "guest":
        _check_guest_link(store["profiles"].get(profile["account_id"]))
    return upsert_profile(store, profile, receiver_alias)


def _persist_profile_grant(
    profile, receiver_alias=None, clear_legacy=False, expected_legacy_token=None
):
    profile = normalize_profile(profile)
    if not profile:
        raise ValueError("invalid Spotify profile grant")

    pruned_account_ids = []

    def persist(latest):
        store = _profile_store(latest)
        for account_id, existing in list(store["profiles"].items()):
            if _grant_is_expired(existing):
                store = remove_profile(store, account_id)
                pruned_account_ids.append(account_id)
        latest["spotify_profiles"] = _publish_profile(store, profile, receiver_alias)
        if clear_legacy:
            current_legacy = latest.get("refresh_token")
            if expected_legacy_token is not None and not (
                isinstance(current_legacy, str)
                and hmac.compare_digest(current_legacy, str(expected_legacy_token))
            ):
                raise RuntimeError("legacy Spotify grant changed during migration")
            latest.pop("refresh_token", None)
            latest.pop("spotify_session", None)

    update_config(persist)
    for account_id in pruned_account_ids:
        _user_tokens.pop(account_id, None)
        _forget_spins(account_id)
        _clear_user_caches(account_id)
    return profile


def _persist_bound_profile_grant(
    profile, receiver_alias, binding, clear_legacy=False, expected_legacy_token=None
):
    """Atomically validate receiver epoch and publish its alias mapping."""
    profile = normalize_profile(profile)
    receiver_alias = normalize_alias(receiver_alias)
    expected_epoch = binding.get("profile_epoch") if isinstance(binding, dict) else None
    if not profile or not receiver_alias or not isinstance(expected_epoch, str):
        return None
    pruned_account_ids = []
    new_epoch = None

    with _receiver_identity_lock:
        if not (
            _receiver_identity["active"]
            and _receiver_identity["alias"] == receiver_alias
            and hmac.compare_digest(str(_receiver_identity["epoch"]), expected_epoch)
        ):
            return None

        def persist(latest):
            store = _profile_store(latest)
            for account_id, existing in list(store["profiles"].items()):
                if _grant_is_expired(existing):
                    store = remove_profile(store, account_id)
                    pruned_account_ids.append(account_id)
            latest["spotify_profiles"] = _publish_profile(store, profile, receiver_alias)
            if clear_legacy:
                current_legacy = latest.get("refresh_token")
                if expected_legacy_token is not None and not (
                    isinstance(current_legacy, str)
                    and hmac.compare_digest(current_legacy, str(expected_legacy_token))
                ):
                    raise RuntimeError("legacy Spotify grant changed during migration")
                latest.pop("refresh_token", None)
                latest.pop("spotify_session", None)

        update_config(persist)
        new_epoch = secrets.token_urlsafe(18)
        _receiver_identity["epoch"] = new_epoch

    for account_id in pruned_account_ids:
        _user_tokens.pop(account_id, None)
        _forget_spins(account_id)
        _clear_user_caches(account_id)
    return new_epoch


def _update_profile_grant(account_id, expected_refresh_token, rotated=None, scopes=None):
    updated = {"ok": False, "refresh_token": expected_refresh_token}

    def mutate(latest):
        store = _profile_store(latest)
        profile = store["profiles"].get(account_id)
        if not profile or not hmac.compare_digest(
            str(profile.get("refresh_token", "")), str(expected_refresh_token)
        ):
            return
        profile = dict(profile)
        if isinstance(rotated, str) and rotated:
            profile["refresh_token"] = rotated
            updated["refresh_token"] = rotated
        if scopes is not None:
            profile["scopes"] = list(scopes)
        latest["spotify_profiles"] = upsert_profile(store, profile)
        updated["ok"] = True

    update_config(mutate)
    return updated


def _remove_legacy_grant(expected_refresh_token=None):
    removed = {"ok": False}

    def clear(latest):
        current = latest.get("refresh_token")
        if expected_refresh_token is not None and not (
            isinstance(current, str)
            and hmac.compare_digest(current, str(expected_refresh_token))
        ):
            return
        if "refresh_token" in latest or "spotify_session" in latest:
            latest.pop("refresh_token", None)
            latest.pop("spotify_session", None)
            removed["ok"] = True

    update_config(clear)
    return removed["ok"]


def _rotate_legacy_grant(expected_refresh_token, rotated_refresh_token):
    if not isinstance(rotated_refresh_token, str) or not rotated_refresh_token:
        return False
    updated = {"ok": False}

    def rotate(latest):
        current = latest.get("refresh_token")
        if isinstance(current, str) and hmac.compare_digest(current, str(expected_refresh_token)):
            latest["refresh_token"] = rotated_refresh_token
            updated["ok"] = True

    update_config(rotate)
    return updated["ok"]


def _clear_user_caches(account_id=None):
    """Invalidate only one profile by default, or all profiles for maintenance."""
    global _playlist_cache, _account_generation
    with _crate_build_lock:
        _account_generation += 1
        if account_id:
            _profile_generations[account_id] = _profile_generations.get(account_id, 0) + 1
            _crate_caches.pop(f"profile:{account_id}", None)
        else:
            _profile_generations.clear()
            _crate_cache.update({"payload": None, "built_at": 0})
            _crate_caches.clear()
            _crate_caches["generic"] = _crate_cache
    if account_id is None:
        _playlist_cache = {"loaded_at": 0, "items": []}


def _prune_expired_profiles(config=None):
    """Remove all expired grants so dormant guests cannot retain capacity."""
    config = load_config() if config is None else config
    store = _profile_store(config)
    expired = {
        account_id: profile
        for account_id, profile in store["profiles"].items()
        if _grant_is_expired(profile)
    }
    legacy = _legacy_grant(config)
    legacy_expired = bool(
        legacy and _grant_is_expired({"account_id": "legacy", **legacy})
    )
    if not expired and not legacy_expired:
        return config

    removed = []
    removed_legacy = {"ok": False}

    def prune(latest):
        latest_store = _profile_store(latest)
        for account_id, profile in list(latest_store["profiles"].items()):
            if _grant_is_expired(profile):
                latest_store = remove_profile(latest_store, account_id)
                removed.append((account_id, list(profile.get("receiver_aliases", []))))
        latest["spotify_profiles"] = latest_store
        latest_legacy = _legacy_grant(latest)
        if latest_legacy and _grant_is_expired({"account_id": "legacy", **latest_legacy}):
            latest.pop("refresh_token", None)
            latest.pop("spotify_session", None)
            removed_legacy["ok"] = True

    update_config(prune)
    identity = _receiver_identity_snapshot()
    active_removed = False
    with _user_token_lock:
        for account_id, aliases in removed:
            _user_tokens.pop(account_id, None)
            _forget_spins(account_id)
            _clear_user_caches(account_id)
            active_removed = active_removed or (
                identity["active"] and identity["alias"] in aliases
            )
    if active_removed:
        _bump_receiver_epoch(identity["epoch"])
    if removed_legacy["ok"]:
        _clear_user_caches()
    return load_config()


def _sweep_stale_profile_state():
    """Evict in-memory token/generation entries that outlived their profile.

    Tokens past expiry are re-fetched on demand anyway, and entries for
    profiles no longer in config can never authorize again; dropping both
    keeps the dicts bounded on a months-long uptime.
    """
    configured = set(_profile_store()["profiles"])
    now = time.time()
    with _user_token_lock:
        for account_id, token in list(_user_tokens.items()):
            if account_id not in configured or token.get("expires_at", 0) <= now:
                _user_tokens.pop(account_id, None)
    with _crate_build_lock:
        for account_id in list(_profile_generations):
            if account_id not in configured:
                _profile_generations.pop(account_id, None)
                _crate_caches.pop(f"profile:{account_id}", None)


def _maybe_prune_expired_profiles(now=None, interval=60):
    """Bound pruning work at a request boundary with a single lock order."""
    global _profile_prune_next
    now = time.monotonic() if now is None else now
    with _profile_prune_lock:
        if now < _profile_prune_next:
            return
        _profile_prune_next = now + max(1, interval)
    _prune_expired_profiles()
    _sweep_stale_profile_state()


def _remove_profile_grant(account_id, expected_refresh_token=None):
    account_id = normalize_identifier(account_id)
    if not account_id:
        return False
    removed = {"ok": False}

    def clear(latest):
        store = _profile_store(latest)
        profile = store["profiles"].get(account_id)
        if not profile:
            return
        if expected_refresh_token is not None and not hmac.compare_digest(
            str(profile.get("refresh_token", "")), str(expected_refresh_token)
        ):
            return
        latest["spotify_profiles"] = remove_profile(store, account_id)
        removed["ok"] = True

    update_config(clear)
    if removed["ok"]:
        _user_tokens.pop(account_id, None)
        _forget_spins(account_id)
        _clear_user_caches(account_id)
    return removed["ok"]


def _disconnect_user_account(account_id=None, expected_refresh_token=None):
    """Forget one profile grant; unbound legacy credentials are separate."""
    global _user_token, _user_token_expiry, _user_token_grant_id
    with _user_token_lock:
        context = _receiver_context()
        account_id = normalize_identifier(
            account_id
            or context.get("account_id")
            or context.get("expired_account_id")
            or context.get("reauthorize_account_id")
        )
        if account_id:
            removed = _remove_profile_grant(account_id, expected_refresh_token)
            if removed and account_id in (
                context.get("account_id"),
                context.get("expired_account_id"),
                context.get("reauthorize_account_id"),
            ):
                _bump_receiver_epoch(context["profile_epoch"])
        else:
            removed = _remove_legacy_grant(expected_refresh_token)
            if removed:
                _clear_user_caches()
        _user_token = None
        _user_token_expiry = 0
        _user_token_grant_id = None
        return removed


def _refresh_token_response(refresh_token, config):
    try:
        response = _http.post(SPOTIFY_TOKEN_URL, data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }, auth=(config.get("client_id", ""), config.get("client_secret", "")), timeout=5)
    except requests.RequestException as error:
        print(f"User token refresh failed: {error}")
        return None, False
    try:
        data = response.json()
    except ValueError:
        data = {}
    invalid_grant = (
        response.status_code == 400
        and isinstance(data, dict)
        and data.get("error") == "invalid_grant"
    )
    if response.status_code != 200:
        print(f"User token refresh error: {response.status_code}")
        return None, invalid_grant
    if not isinstance(data, dict):
        return None, False
    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        return None, False
    return data, False


def _maybe_migrate_legacy_profile(context):
    """Migrate only when legacy `/me.id` exactly matches receiver username.

    A legacy grant has no receiver binding. Guessing would expose one account's
    library to another caster, so a mismatch remains quarantined until an
    explicit owner-approved OAuth pairing replaces it.
    """
    expired_account_id = context.get("expired_account_id")
    if expired_account_id:
        _disconnect_user_account(expired_account_id)
        context = _receiver_context()
    if context.get("reauth_required"):
        return context
    if context.get("profile_state") != "unlinked" or not context.get("receiver_alias"):
        return context
    config = load_config()
    legacy = _legacy_grant(config)
    if not legacy:
        return context
    if _grant_is_expired({"account_id": "legacy", **legacy}):
        _remove_legacy_grant(legacy["refresh_token"])
        return context
    marker = hashlib.sha256(
        f"{context['receiver_alias']}\0{legacy['refresh_token']}".encode()
    ).hexdigest()
    if _legacy_migration_attempts.get(marker):
        return context
    _legacy_migration_attempts.set(marker, True)

    with _user_token_lock:
        data, invalid_grant = _refresh_token_response(legacy["refresh_token"], config)
        if invalid_grant:
            _remove_legacy_grant(legacy["refresh_token"])
            return context
        if not data:
            return context
        rotated = data.get("refresh_token")
        if isinstance(rotated, str) and rotated and rotated != legacy["refresh_token"]:
            if not _rotate_legacy_grant(legacy["refresh_token"], rotated):
                return context
            legacy["refresh_token"] = rotated
        identity = _spotify_current_user(data["access_token"])
        if not identity or identity["receiver_alias"] != context["receiver_alias"]:
            return context
        binding = {
            "receiver_alias": context["receiver_alias"],
            "profile_epoch": context["profile_epoch"],
        }
        if not _receiver_binding_matches(binding, refresh=True):
            return _receiver_context()
        refresh_token = legacy["refresh_token"]
        profile = {
            **identity,
            "refresh_token": refresh_token,
            "kind": legacy["kind"],
            "connected_at": legacy["connected_at"],
            "expires_at": legacy["expires_at"],
            # Pre-profile grants do not carry a trustworthy OAuth issuance
            # timestamp. Preserve the unknown lifecycle until provider
            # invalid_grant or the listener explicitly reauthorizes.
            "authorized_at": legacy.get("authorized_at"),
            "reauthorize_at": legacy.get("reauthorize_at"),
            "scopes": _granted_scopes(data.get("scope")),
            "receiver_aliases": [],
        }
        try:
            committed_epoch = _persist_bound_profile_grant(
                profile,
                context["receiver_alias"],
                binding,
                clear_legacy=True,
                expected_legacy_token=refresh_token,
            )
        except (AliasCollisionError, ValueError, RuntimeError):
            return context
        if not committed_epoch:
            return _receiver_context()
        expiry = time.time() + _token_lifetime(data.get("expires_in"))
        _user_tokens[identity["account_id"]] = {
            "access_token": data["access_token"],
            "expires_at": expiry,
            "grant_id": hashlib.sha256(refresh_token.encode()).hexdigest(),
        }
        return _receiver_context()


def get_user_token(account_id=None, profile_epoch=None):
    """Return a cached/refreshed token for one explicitly selected profile."""
    if account_id is None:
        configured_ids = set(_profile_store()["profiles"])
        with _user_token_lock:
            for stale_account_id in set(_user_tokens) - configured_ids:
                _user_tokens.pop(stale_account_id, None)
                _clear_user_caches(stale_account_id)
        legacy = _legacy_grant()
        if legacy and _grant_is_expired({"account_id": "legacy", **legacy}):
            _remove_legacy_grant(legacy["refresh_token"])
        context = _maybe_migrate_legacy_profile(_receiver_context())
        account_id = context.get("account_id")
        profile_epoch = context.get("profile_epoch")
    account_id = normalize_identifier(account_id)
    if not account_id:
        return None
    return _profile_access_token(
        account_id, lambda: _profile_epoch_matches(account_id, profile_epoch)
    )


def _profile_access_token(account_id, still_authorized):
    """Return one profile's token while `still_authorized()` stays true."""
    global _user_token, _user_token_expiry, _user_token_grant_id
    if not still_authorized():
        return None

    with _user_token_lock:
        config = load_config()
        profile = _profile_by_id(account_id, config)
        if not profile:
            _user_tokens.pop(account_id, None)
            _clear_user_caches(account_id)
            return None
        refresh_token = profile["refresh_token"]
        if _grant_is_expired(profile):
            _disconnect_user_account(account_id, refresh_token)
            return None
        if _grant_reauthorization_due(profile):
            _user_tokens.pop(account_id, None)
            return None
        client_id = config.get("client_id", "")
        client_secret = config.get("client_secret", "")
        if not client_id or not client_secret:
            return None

        grant_id = hashlib.sha256(refresh_token.encode()).hexdigest()
        cached = _user_tokens.get(account_id)
        if (
            cached
            and cached.get("grant_id") == grant_id
            and cached.get("expires_at", 0) > time.time() + 60
        ):
            return cached["access_token"] if still_authorized() else None

        if not still_authorized():
            return None
        data, invalid_grant = _refresh_token_response(refresh_token, config)
        if invalid_grant:
            _disconnect_user_account(account_id, refresh_token)
            return None
        if not data:
            return None
        rotated = data.get("refresh_token")
        rotated = rotated if isinstance(rotated, str) and rotated else None
        scopes = _granted_scopes(data.get("scope"), profile.get("scopes", []))
        update = _update_profile_grant(account_id, refresh_token, rotated, scopes)
        if not update["ok"]:
            return None
        refresh_token = update["refresh_token"]
        if not still_authorized():
            return None
        grant_id = hashlib.sha256(refresh_token.encode()).hexdigest()
        expiry = time.time() + _token_lifetime(data.get("expires_in"))
        cached = {
            "access_token": data["access_token"],
            "expires_at": expiry,
            "grant_id": grant_id,
        }
        _user_tokens[account_id] = cached
        _user_token = cached["access_token"]
        _user_token_expiry = expiry
        _user_token_grant_id = grant_id
        return cached["access_token"]


def get_local_ip():
    """Return the LAN IP reachable by phones on the same network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def get_public_base_url():
    config = load_config()
    configured = os.environ.get("PUBLIC_BASE_URL") or config.get("public_base_url")
    if configured:
        return configured.rstrip("/")
    return f"http://{get_local_ip()}:{SERVER_PORT}"


class OAuthOriginError(RuntimeError):
    def __init__(self, message, expected_url=None, status_code=503):
        self.expected_url = expected_url
        self.status_code = status_code
        super().__init__(message)


class ReceiverIdentityError(RuntimeError):
    def __init__(self, message, code="receiver_unavailable", status_code=409):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def _url_origin(url):
    try:
        parsed = urllib.parse.urlsplit(str(url))
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return parsed.scheme.lower(), parsed.hostname.lower(), port
    except (TypeError, ValueError):
        return None


def get_oauth_public_base_url(config=None):
    """Canonical externally-visible origin used by pairing and OAuth."""
    config = config or load_config()
    configured = os.environ.get("PUBLIC_BASE_URL") or config.get("public_base_url")
    if not configured:
        raise OAuthOriginError(
            "OAuth pairing requires PUBLIC_BASE_URL (or config public_base_url)"
        )
    parsed = urllib.parse.urlsplit(str(configured))
    if (
        _url_origin(configured) is None
        or parsed.path not in ("", "/")
        or "?" in str(configured)
        or "#" in str(configured)
        or parsed.query
        or parsed.fragment
    ):
        raise OAuthOriginError("public_base_url must be a bare http(s) origin")
    return str(configured).rstrip("/")


def get_oauth_redirect_uri(config=None):
    """Return the exact Spotify OAuth redirect URI used for login and token exchange."""
    config = config or load_config()
    public_base = get_oauth_public_base_url(config)
    configured = os.environ.get("SPOTIFY_REDIRECT_URI") or config.get("redirect_uri")
    redirect_uri = configured or f"{public_base}/callback"
    if _url_origin(redirect_uri) != _url_origin(public_base):
        raise OAuthOriginError("redirect_uri must share the public_base_url origin")
    parsed = urllib.parse.urlsplit(str(redirect_uri))
    if (
        parsed.path != "/callback"
        or "?" in str(redirect_uri)
        or "#" in str(redirect_uri)
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise OAuthOriginError("redirect_uri must be exactly public_base_url/callback")
    return str(redirect_uri)


def _origin_hostname_is_loopback(hostname):
    if not isinstance(hostname, str) or not hostname:
        return False
    folded = hostname.rstrip(".").casefold()
    if folded == "localhost" or folded.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(folded)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped and mapped.is_loopback)


def _phone_pairing_configuration(config=None):
    """Return bounded syntactic configuration state for phone OAuth pairing.

    This deliberately does not claim that DNS, TLS, proxy routing or Spotify's
    dashboard registration is reachable. Exact reasons are owner-only.
    """
    config = load_config() if config is None else config
    configured = os.environ.get("PUBLIC_BASE_URL") or config.get("public_base_url")
    if not configured:
        return {"configured": False, "reason": "public_origin_missing"}
    try:
        public_base = get_oauth_public_base_url(config)
        parsed = urllib.parse.urlsplit(public_base)
    except OAuthOriginError:
        return {"configured": False, "reason": "public_origin_invalid"}
    if _origin_hostname_is_loopback(parsed.hostname):
        return {"configured": False, "reason": "loopback_origin"}
    if parsed.scheme.lower() != "https":
        return {"configured": False, "reason": "https_required"}
    try:
        get_oauth_redirect_uri(config)
    except OAuthOriginError:
        return {"configured": False, "reason": "redirect_uri_invalid"}
    if not config.get("client_id") or not config.get("client_secret"):
        return {"configured": False, "reason": "client_credentials_missing"}
    return {"configured": True, "reason": None}


def _request_uses_public_origin(public_base):
    expected = _url_origin(public_base)
    if expected is None:
        return False
    if _url_origin(request.host_url) == expected:
        return True
    # Explicit PUBLIC_BASE_URL is the trust anchor for TLS-terminating reverse
    # proxies. Do not consume X-Forwarded-*; require their preserved Host to
    # match the configured public host/port instead.
    try:
        host = urllib.parse.urlsplit(f"//{request.host}")
        expected_host = urllib.parse.urlsplit(public_base)
        supplied_port = host.port
        expected_port = expected_host.port or (443 if expected_host.scheme == "https" else 80)
        default_port = 443 if expected_host.scheme == "https" else 80
        return (
            host.hostname
            and host.hostname.lower() == expected_host.hostname.lower()
            and (
                supplied_port == expected_port
                or (supplied_port is None and expected_port == default_port)
            )
        )
    except (TypeError, ValueError, AttributeError):
        return False


COMMAND_UNCONFIRMED = "unconfirmed"
QUEUE_UNCONFIRMED = "The player did not confirm in time. Check the queue in Spotify before adding this again."


def _command_may_have_run(error):
    """Whether the receiver may still act on a command it never answered.

    A refused or timed-out connection never delivered it. A read timeout, or a
    connection dropped after sending, leaves the outcome unknown, so the caller
    must neither report failure nor send the command again another way.
    """
    cause = error.args[0] if error.args else None
    return isinstance(error, requests.ReadTimeout) or isinstance(cause, (ProtocolError, ReadTimeoutError))


def _command_response(msg, **extra):
    """200 for an answered command, 202 for one the receiver never confirmed."""
    if msg == COMMAND_UNCONFIRMED:
        return jsonify({"status": COMMAND_UNCONFIRMED, **extra}), 202
    return jsonify({"status": "ok", **extra})


def control_playback_local(action):
    """Control playback through go-librespot's local API."""
    paths = {
        "next": "/player/next",
        "previous": "/player/prev",
        "play-pause": "/player/playpause",
    }
    path = paths.get(action)
    if not path:
        return False, "Unknown action"

    try:
        resp = _http.post(f"{GO_LIBRESPOT_API_BASE}{path}", timeout=1.5)
    except requests.RequestException as e:
        if _command_may_have_run(e):
            return True, COMMAND_UNCONFIRMED
        return False, f"Local player API unavailable: {e}"

    if resp.status_code == 200:
        return True, "ok"
    if resp.status_code == 204:
        return False, "No active local player session"
    return False, f"Local player API error: {resp.status_code}"


def play_uri_local(uri, skip_to_uri=None):
    """Start playback of a Spotify URI through go-librespot's local API.

    Pass skip_to_uri to begin a context (album/playlist) at a specific track,
    so the rest of the record keeps playing after it — go-librespot's
    /player/play accepts a `skip_to_uri` alongside the context `uri`.
    """
    if not uri or not uri.startswith("spotify:"):
        return False, "Invalid Spotify URI"

    payload = {"uri": uri}
    if skip_to_uri:
        payload["skip_to_uri"] = skip_to_uri

    try:
        resp = _http.post(
            f"{GO_LIBRESPOT_API_BASE}/player/play",
            json=payload,
            timeout=2.5,
        )
    except requests.RequestException as e:
        if _command_may_have_run(e):
            return True, COMMAND_UNCONFIRMED
        return False, f"Local player API unavailable: {e}"

    if resp.status_code == 200:
        return True, "ok"
    if resp.status_code == 204:
        return False, "Local player is not ready yet"
    return False, f"Local player API error: {resp.status_code}"


def control_playback_web_api(action):
    """Opt-in legacy fallback, strictly targeted to a configured Pi device."""
    token = get_user_token()
    if not token:
        return False, "No Spotify Web API token configured"

    headers = {"Authorization": f"Bearer {token}"}
    expected_device_id = (load_config().get("legacy_web_api_device_id") or "").strip()
    if not expected_device_id:
        return False, "Legacy fallback requires legacy_web_api_device_id"
    try:
        state_resp = _http.get(f"{SPOTIFY_API_BASE}/me/player", headers=headers, timeout=5)
        if state_resp.status_code != 200:
            return False, f"Could not verify active player: {state_resp.status_code}"
        state = state_resp.json()
        active_device_id = ((state.get("device") or {}).get("id") or "").strip()
        if not active_device_id or active_device_id != expected_device_id:
            return False, "Refusing to control a different Spotify device"
        params = {"device_id": expected_device_id}

        if action == "next":
            r = _http.post(f"{SPOTIFY_API_BASE}/me/player/next", headers=headers, params=params, timeout=5)
        elif action == "previous":
            r = _http.post(f"{SPOTIFY_API_BASE}/me/player/previous", headers=headers, params=params, timeout=5)
        elif action == "play-pause":
            if state.get("is_playing", False):
                r = _http.put(f"{SPOTIFY_API_BASE}/me/player/pause", headers=headers, params=params, timeout=5)
            else:
                r = _http.put(f"{SPOTIFY_API_BASE}/me/player/play", headers=headers, params=params, timeout=5)
        else:
            return False, "Unknown action"

        if r.status_code in (200, 202, 204):
            return True, "ok"
        return False, f"Spotify API error: {r.status_code}"
    except Exception as e:
        return False, str(e)


def control_playback(action):
    """Control playback locally; remote-device fallback is explicit opt-in."""
    ok, msg = control_playback_local(action)
    if ok:
        return True, msg

    if bool(load_config().get("allow_web_api_control_fallback", False)):
        return control_playback_web_api(action)

    return False, msg


# ── HTTP trust boundary ─────────────────────────────────────

_rate_lock = threading.Lock()
_rate_buckets = OrderedDict()


def _remote_is_loopback():
    try:
        address = ipaddress.ip_address(request.remote_addr or "")
        if address.is_loopback:
            return True
        mapped = getattr(address, "ipv4_mapped", None)
        return bool(mapped and mapped.is_loopback)
    except ValueError:
        return False


def _request_host_is_loopback():
    """Require a literal local Host; a DNS name can be rebound to loopback."""
    try:
        parsed = urllib.parse.urlsplit(f"//{request.host}")
        hostname = parsed.hostname or ""
        # Accessing port validates malformed/out-of-range values.
        parsed.port
    except (TypeError, ValueError):
        return False
    if hostname.casefold() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped and mapped.is_loopback)


def _backlight_request_is_trusted_local():
    # A reverse proxy normally connects from loopback and may rewrite Host to
    # its backend address. Forwarding markers therefore disqualify implicit
    # kiosk trust even when both socket/Host otherwise look local. A marker-free
    # proxy is indistinguishable at this layer and must preserve the public Host.
    forwarding_headers = (
        "Forwarded",
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "X-Forwarded-Proto",
        "Via",
    )
    return bool(
        _remote_is_loopback()
        and _request_host_is_loopback()
        and not any(request.headers.get(header) for header in forwarding_headers)
    )


def _owner_token():
    config = load_config()
    security = config.get("security") if isinstance(config.get("security"), dict) else {}
    return os.environ.get("OWNER_TOKEN") or security.get("owner_token") or config.get("owner_token") or ""


def _owner_session_binding(owner_token):
    secret = app.secret_key
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not isinstance(secret, bytes) or not isinstance(owner_token, str) or not owner_token:
        return ""
    return hmac.new(
        secret,
        b"spotify-display-owner-session\0" + owner_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _is_owner_request():
    if _backlight_request_is_trusted_local():
        return True
    expected = _owner_token()
    if not expected:
        return False
    session_binding = session.get("owner_token_binding")
    expected_binding = _owner_session_binding(expected)
    if (
        isinstance(session_binding, str)
        and session_binding
        and expected_binding
        and hmac.compare_digest(session_binding, expected_binding)
    ):
        return True
    supplied = request.headers.get("X-Owner-Token", "")
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    return bool(supplied) and _same_secret(supplied, expected)


def _browser_would_drop_session_cookie():
    if not app.config.get("SESSION_COOKIE_SECURE") or request.is_secure or _request_host_is_loopback():
        return False
    # Behind the TLS proxy the browser's own connection is https.
    public_base = os.environ.get("PUBLIC_BASE_URL") or load_config().get("public_base_url")
    return not (str(public_base).lower().startswith("https://") and _request_uses_public_origin(public_base))


def owner_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not _is_owner_request():
            return jsonify({
                "error": "Owner authorization required",
                "hint": "Use the local kiosk or configure an OWNER_TOKEN",
            }), 401
        return fn(*args, **kwargs)
    return wrapped


def oauth_initiation_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        pairing = session.pop("oauth_pairing", None)
        if isinstance(pairing, dict):
            try:
                permitted_until = float(pairing.get("expires_at") or 0)
            except (TypeError, ValueError):
                permitted_until = 0
            epoch = pairing.get("profile_epoch")
            # Missing kind is a pre-v2 bounded pairing; never broaden it during
            # a rolling upgrade.
            profile_kind = pairing.get("profile_kind", "guest")
            current = _receiver_identity_snapshot()
            if (
                time.time() < permitted_until
                and epoch
                and profile_kind in ("household", "guest")
            ):
                if not (
                    current["active"]
                    and hmac.compare_digest(str(current["epoch"]), str(epoch))
                ):
                    raise ReceiverIdentityError(
                        "Spotify receiver changed before authorization started",
                        code="profile_changed",
                    )
                g.oauth_pairing_authorized = True
                g.oauth_profile_kind = profile_kind
                g.oauth_pairing_id = pairing.get("pairing_id")
                # Flask's signed cookie is readable by the browser. Keep raw
                # receiver/account identifiers server-side; only this opaque
                # random epoch crosses the cookie boundary.
                g.oauth_receiver_binding = {"profile_epoch": epoch}
                return fn(*args, **kwargs)
        if _is_owner_request():
            return fn(*args, **kwargs)
        return jsonify({"error": "An owner-approved pairing link is required"}), 401
    return wrapped


def _new_pairing_url(reuse=False, expected_epoch=None, profile_kind="household", pairing_id=None):
    with _pairing_lock:
        public_base = get_oauth_public_base_url()
        if profile_kind not in ("household", "guest"):
            raise ValueError("profile_kind must be household or guest")
        pairing_config = _phone_pairing_configuration()
        if not pairing_config["configured"]:
            raise OAuthOriginError(
                f"Phone pairing unavailable ({pairing_config['reason']})"
            )
        context = _receiver_context()
        if context["profile_state"] == "no_receiver" or not context.get("receiver_alias"):
            raise ReceiverIdentityError(
                "Play on Pi Display before linking a Spotify library profile"
            )
        if expected_epoch is not None and not _same_secret(
            expected_epoch, context["profile_epoch"]
        ):
            raise ReceiverIdentityError(
                "Spotify receiver changed; refresh before creating a pairing link",
                code="profile_changed",
            )
        if (
            reuse
            and _kiosk_pairing.get("profile_epoch") == context["profile_epoch"]
            and _kiosk_pairing.get("profile_kind") in ("household", "guest")
        ):
            # Token consumption must not reset an owner-selected bounded guest
            # policy. Kiosk polling may rotate the one-use URL, but it retains
            # the selected policy for this receiver epoch.
            profile_kind = _kiosk_pairing["profile_kind"]
        if profile_kind == "guest":
            _check_guest_link(profile_for_alias(_profile_store(load_config()), context["receiver_alias"]))
        if (
            reuse
            and _kiosk_pairing["url"]
            and _kiosk_pairing["expires_at"] > time.time() + 60
            and _kiosk_pairing.get("profile_epoch") == context["profile_epoch"]
            and _pairing_tokens.get(_kiosk_pairing["digest"]) is not None
        ):
            # An explicit owner-selected guest link remains authoritative when
            # the kiosk later asks to reuse its prompt.
            return _kiosk_pairing["url"]
        previous_digest = _kiosk_pairing.get("digest")
        if previous_digest:
            _pairing_tokens.pop(previous_digest, None)
        # Twelve Crockford/base32 characters carry 60 bits of entropy while
        # remaining practical to type from the physical display into a phone.
        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        token = "".join(secrets.choice(alphabet) for _ in range(12))
        digest = hashlib.sha256(token.encode()).hexdigest()
        _pairing_tokens.set(digest, {
            "profile_epoch": context["profile_epoch"],
            "profile_kind": profile_kind,
            "pairing_id": pairing_id,
        }, ttl=10 * 60)
        url = f"{public_base}/pair/{token}"
        _kiosk_pairing.update({
            "url": url,
            "digest": digest,
            "expires_at": time.time() + 10 * 60,
            "profile_epoch": context["profile_epoch"],
            "profile_kind": profile_kind,
        })
        return url


def _same_origin(url):
    supplied = _url_origin(url)
    if supplied is None:
        return False
    if supplied == _url_origin(request.host_url):
        return True
    # A configured public origin permits a TLS reverse proxy to forward to
    # loopback HTTP without trusting spoofable X-Forwarded-* headers.
    config = load_config()
    public_base = os.environ.get("PUBLIC_BASE_URL") or config.get("public_base_url")
    return bool(public_base) and supplied == _url_origin(public_base)


def _rate_limit(max_requests, window_seconds):
    now = time.monotonic()
    key = (request.remote_addr or "unknown", request.endpoint or request.path)
    with _rate_lock:
        bucket = _rate_buckets.setdefault(key, deque())
        while bucket and bucket[0] <= now - window_seconds:
            bucket.popleft()
        if len(bucket) >= max_requests:
            return False
        bucket.append(now)
        _rate_buckets.move_to_end(key)
        while len(_rate_buckets) > 1024:
            _rate_buckets.popitem(last=False)
    return True


def _mutation_rate_policy(path):
    """Return a bounded route-specific (requests, seconds) allowance."""
    if path in ("/api/crate/refresh", "/api/vinyls/covers/refresh"):
        return 3, 60
    if path in ("/api/control/volume", "/api/backlight"):
        # The kiosk coalesces these gestures at roughly 150ms. Leave margin
        # for retries/final-value delivery while retaining a finite ceiling.
        return 120, 10
    if path.startswith("/api/wled/") or path.startswith("/api/auth/"):
        return 10, 60
    if path.startswith("/api/control/"):
        return 40, 10
    return 40, 10


def _request_json_object():
    """Return a JSON object, never a truthy wrong-shaped JSON value."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


@app.before_request
def secure_request_boundary():
    _maybe_prune_expired_profiles()
    # Waitress imports the app rather than running __main__, so start daemon
    # workers lazily on the first real request. Tests explicitly skip this.
    if not app.testing and os.environ.get("SPOTIFY_DISPLAY_DISABLE_BACKGROUND") != "1":
        _start_background_services()

    if request.method == "HEAD" and (
        request.path in ("/join", "/login", "/callback") or request.path.startswith("/pair/")
    ):
        # Link previews and scanners probe with HEAD; Flask would run the GET
        # handler and spend a one-use link before the phone opens it.
        return Response(status=405, headers={"Allow": "GET"})

    if request.method == "GET" and request.path == "/api/lyrics":
        if not _rate_limit(10, 60):
            response = jsonify({"error": "Too many lyrics requests"})
            response.status_code = 429
            response.headers["Retry-After"] = "60"
            return response

    if request.method == "GET" and (
        request.path.startswith("/pair/")
        or (request.path == "/join" and request.args.get("pair"))
    ):
        if not _rate_limit(20, 60):
            response = jsonify({"error": "Too many pairing attempts"})
            response.status_code = 429
            response.headers["Retry-After"] = "60"
            return response

    if request.method == "GET" and request.path == "/api/library/item":
        if not _rate_limit(60, 60):
            response = jsonify({"error": "Too many library requests"})
            response.status_code = 429
            response.headers["Retry-After"] = "60"
            return response

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # Browsers provide at least one of these signals. CLI/system clients
        # without browser headers remain backwards compatible on the LAN.
        origin = request.headers.get("Origin")
        # The radio's extension saves the playlist chosen, and the songs rated,
        # on its screen. Its origin is fixed by the key in radio/manifest.json.
        from_radio = origin == RADIO_EXTENSION_ORIGIN and request.path in RADIO_EXTENSION_PATHS
        if not from_radio and request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
            return jsonify({"error": "Cross-site request rejected"}), 403
        referer = request.headers.get("Referer")
        if origin and not from_radio and not _same_origin(origin):
            return jsonify({"error": "Origin mismatch"}), 403
        if not origin and referer and not _same_origin(referer):
            return jsonify({"error": "Referer mismatch"}), 403

        limit, window = _mutation_rate_policy(request.path)
        if not _rate_limit(limit, window):
            return jsonify({"error": "Too many requests"}), 429


# Heading and next step for each way the phone flow can stop, keyed by the JSON
# error's code/reason. Fixed text only: nothing from the request is echoed.
_PHONE_MESSAGES = {
    "link_used": (
        "This link has expired or already been used",
        "Pairing links work once and last ten minutes. Use the new link on the display, "
        "or ask the owner to make one.",
    ),
    "household_linked": (
        "This library is already linked",
        "Your household library is unchanged. To invite a guest, have them play on Pi Display "
        "from their own Spotify account first.",
    ),
    "access_denied": (
        "Nothing was linked",
        "You cancelled on Spotify's page. If you change your mind, use the new link on the display.",
    ),
    "sign_in_expired": (
        "That sign-in ran out of time",
        "Use the new link on the display and sign in again within a few minutes.",
    ),
    "receiver_account_mismatch": (
        "That is a different Spotify account",
        "Sign in with the account that is playing on Pi Display. To link this one instead, "
        "play something on Pi Display from it first, then use the new link on the display.",
    ),
    "profile_changed": (
        "The listener changed",
        "The account playing on Pi Display changed while you were signing in. Play something "
        "from your account, then use the new link on the display.",
    ),
    "alias_collision": (
        "This account is already linked another way",
        "Ask the owner to open Settings on the display, disconnect the old link, and make a new link.",
    ),
    "profile_limit": (
        "The display has no room for another account",
        "Ask the owner to open Settings on the display and disconnect an account that is no longer used.",
    ),
    "rate_limited": (
        "Too many tries",
        "Wait a minute, then use the link on the display again.",
    ),
    "setup": (
        "Phone linking needs attention",
        "Ask the owner to check the Spotify and public address settings for this display. "
        "You can still play music by choosing Pi Display in Spotify.",
    ),
    "upstream": (
        "Spotify did not finish signing you in",
        "Nothing was linked. Wait a moment, then use the new link on the display.",
    ),
}


def _phone_message_key(response):
    payload = response.get_json(silent=True)
    payload = payload if isinstance(payload, dict) else {}
    for name in ("code", "reason"):
        key = payload.get(name)
        if isinstance(key, str) and key in _PHONE_MESSAGES:
            return key
    if payload.get("code") == "receiver_unavailable":
        return "profile_changed"
    if response.status_code == 429:
        return "rate_limited"
    if getattr(g, "phone_setup_error", False):
        return "setup"
    if request.path == "/callback":
        return "sign_in_expired" if response.status_code == 400 and "reason" not in payload else "upstream"
    return "link_used" if response.status_code < 500 else "setup"  # /login without app credentials


@app.after_request
def phone_error_page(response):
    """Show people on a phone a next step; API clients still get the JSON."""
    if (
        response.status_code < 400
        or not (request.path in ("/join", "/login", "/callback") or request.path.startswith("/pair/"))
        or "text/html" not in request.headers.get("Accept", "").lower()
    ):
        return response
    title, message = _PHONE_MESSAGES[_phone_message_key(response)]
    response.set_data(render_template(
        "phone-message.html", title=title, message=message,
        on_display=_backlight_request_is_trusted_local(),
    ))
    response.mimetype = "text/html"
    return response


@app.after_request
def security_headers(response):
    if request.path == "/api/now-playing" and _vinyl_covers.revision and _backlight_request_is_trusted_local():
        response.headers["X-Vinyl-Grid"] = str(_vinyl_covers.revision)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
        "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "font-src 'self' data:; img-src 'self' https: data: blob:; connect-src 'self'",
    )
    if request.path.startswith((
        "/api/auth/",
        "/api/backlight",
        "/api/crate",
        "/api/idle/",
        "/api/wled",
        "/api/diagnostics",
        "/api/library/",
        "/api/vinyls",
        "/api/owner/",
        "/owner",
        "/callback",
        "/login",
        "/join",
        "/pair/",
    )):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(413)
def request_too_large(_error):
    return jsonify({"error": "Request body too large"}), 413


@app.errorhandler(ConfigWriteRefused)
def config_write_refused(error):
    return jsonify({
        "error": "Configuration repair required; write refused",
        "config": {"ok": False, "state": error.state, "writable": False},
    }), 503


@app.errorhandler(OAuthOriginError)
def oauth_origin_error(error):
    g.phone_setup_error = True
    payload = {"error": str(error)}
    if error.expected_url:
        payload["expected_url"] = error.expected_url
    return jsonify(payload), error.status_code


@app.errorhandler(ReceiverIdentityError)
def receiver_identity_error(error):
    return jsonify({
        "error": str(error),
        "code": error.code,
        **_public_profile_context(),
    }), error.status_code


# ── UI routes ────────────────────────────────────────────────

@app.route("/")
def index():
    local = _backlight_request_is_trusted_local()
    if local and request.args.get("classic") != "1":
        settings = longplay.preferences(sys.modules[__name__])
        if settings["player"] == "longplay" or request.args.get("longplay") == "1":
            return render_template(
                "longplay.html", radio=bool(_radio_playlist_url()), settings=settings,
            )
    return render_template(
        "index.html",
        radio=bool(_radio_playlist_url()) and _backlight_request_is_trusted_local(),
    )


@app.route("/owner")
def owner_page():
    """Public shell; account and device details stay behind owner APIs."""
    return render_template(
        "owner.html", panel=_backlight_request_is_trusted_local(),
        longplay_on=longplay.preferences(sys.modules[__name__])["player"] == "longplay"
        if _backlight_request_is_trusted_local() else False,
    )


@app.route("/connect")
def connect():
    """Mobile-friendly page explaining how to connect to Pi Display."""
    return render_template("connect.html")


def _guest_session_hours(config):
    try:
        hours = float(config.get("guest_session_hours", 12))
    except (TypeError, ValueError):
        hours = 12
    return max(1, min(hours, 168))


def _consume_pairing_token(token):
    if isinstance(token, str) and re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{12}", token.upper()):
        token = token.upper()
    digest = hashlib.sha256(str(token).encode()).hexdigest()
    binding = _pairing_tokens.pop(digest, None)
    if not isinstance(binding, dict):
        return jsonify({"error": "Pairing link is invalid, expired, or already used"}), 400
    with _pairing_lock:
        if _kiosk_pairing["digest"] == digest:
            # Retain profile_epoch/profile_kind so a normal kiosk poll cannot
            # replace an explicitly bounded guest link with a household link.
            _kiosk_pairing.update({
                "url": None,
                "digest": None,
                "expires_at": 0,
            })
    session["oauth_pairing"] = {
        **binding,
        "expires_at": time.time() + 5 * 60,
    }
    return redirect("/join")


@app.route("/pair/<token>")
def pair(token):
    """Consume a human-typeable one-use pairing token."""
    return _consume_pairing_token(token)


@app.route("/join")
def join():
    """Consume a legacy pairing query or show the household OAuth handoff."""
    token = request.args.get("pair", "")
    if token:
        return _consume_pairing_token(token)
    pairing = session.get("oauth_pairing")
    guest = isinstance(pairing, dict) and pairing.get("profile_kind", "guest") == "guest"
    return render_template(
        "join.html", guest=guest, guest_hours=f"{_guest_session_hours(load_config()):g}"
    )


@app.route("/login")
@oauth_initiation_required
def login():
    """Start a state-bound OAuth flow using PKCE S256."""
    config = load_config()
    client_id = config.get("client_id", "")
    if not client_id:
        return "Spotify client_id is missing from config.json", 500
    paired = bool(getattr(g, "oauth_pairing_authorized", False))
    profile_kind = getattr(g, "oauth_profile_kind", "household")
    if profile_kind not in ("household", "guest"):
        profile_kind = "household"
    # Playback normally stays inside the loopback receiver; Web API playback
    # authority is requested only when its legacy fallback is explicitly on.
    requested_scopes = _oauth_scopes(config, profile_kind)
    scope = " ".join(requested_scopes)
    public_base = get_oauth_public_base_url(config)
    if not _request_uses_public_origin(public_base):
        raise OAuthOriginError(
            "Open OAuth from the configured public origin",
            expected_url=f"{public_base}/login",
            status_code=409,
        )
    redirect_uri = get_oauth_redirect_uri(config)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    session["spotify_oauth"] = {
        "state": state,
        "verifier": verifier,
        "created_at": time.time(),
        "paired": paired,
        "profile_kind": profile_kind,
        "pairing_id": getattr(g, "oauth_pairing_id", None),
        # Kept for safe deserialisation by an in-flight browser during a
        # rolling upgrade. New household pairings deliberately set False.
        "guest": profile_kind == "guest",
        "requested_scopes": requested_scopes,
        "receiver_binding": getattr(g, "oauth_receiver_binding", None),
    }
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return redirect(f"{SPOTIFY_AUTH_URL}?{params}")


@app.route("/callback")
def callback():
    """Complete a state-bound OAuth grant and replace account caches safely."""
    config = load_config()
    public_base = get_oauth_public_base_url(config)
    if not _request_uses_public_origin(public_base):
        raise OAuthOriginError(
            "OAuth callback arrived on a different origin",
            expected_url=get_oauth_redirect_uri(config),
            status_code=400,
        )
    code = request.args.get("code")
    error = request.args.get("error")
    if error or not code:
        reason = "access_denied" if error == "access_denied" else "provider_error" if error else "no_code"
        return jsonify({"error": "Authorization failed", "reason": reason}), 400

    flow = session.pop("spotify_oauth", None)
    supplied_state = request.args.get("state", "")
    if not isinstance(flow, dict) or not supplied_state:
        return jsonify({"error": "OAuth session is missing or expired"}), 400
    expected_state = str(flow.get("state") or "")
    try:
        flow_age = time.time() - float(flow.get("created_at") or 0)
    except (TypeError, ValueError):
        flow_age = float("inf")
    if flow_age < 0 or flow_age > 10 * 60 or not _same_secret(supplied_state, expected_state):
        return jsonify({"error": "Invalid or expired OAuth state"}), 400

    paired = bool(flow.get("paired", flow.get("guest")))
    profile_kind = flow.get("profile_kind")
    if profile_kind not in ("household", "guest"):
        profile_kind = "guest" if flow.get("guest") else "household"
    guest = profile_kind == "guest"
    binding = flow.get("receiver_binding")
    if paired and not isinstance(binding, dict):
        return jsonify({"error": "Paired OAuth is missing its receiver binding"}), 400
    if isinstance(binding, dict) and not _receiver_binding_matches(binding, refresh=True):
        return jsonify({
            "error": "Spotify receiver changed during authorization",
            "code": "profile_changed",
            **_public_profile_context(),
        }), 409

    redirect_uri = get_oauth_redirect_uri(config)

    try:
        resp = _http.post(SPOTIFY_TOKEN_URL, data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": flow.get("verifier", ""),
        }, auth=(config["client_id"], config["client_secret"]), timeout=10)

        if resp.status_code != 200:
            return jsonify({"error": "Token exchange failed", "status": resp.status_code}), 502

        data = resp.json()
        if not isinstance(data, dict):
            return jsonify({"error": "Spotify returned an invalid token response"}), 502
        refresh_token = data.get("refresh_token")
        access_token = data.get("access_token")
        if (
            not isinstance(refresh_token, str)
            or not refresh_token
            or not isinstance(access_token, str)
            or not access_token
        ):
            return jsonify({"error": "Spotify returned an incomplete token response"}), 502

        identity = _spotify_current_user(access_token)
        if not identity:
            return jsonify({"error": "Spotify account identity lookup failed"}), 502
        receiver_alias = identity["receiver_alias"]
        current = _receiver_identity_snapshot()
        if isinstance(binding, dict) and receiver_alias != current.get("alias"):
            return jsonify({
                "error": "The authorized Spotify account does not match the active receiver",
                "code": "receiver_account_mismatch",
            }), 409

        connected_at = time.time()
        authorized_at = connected_at
        reauthorize_at = reauthorization_deadline(authorized_at)
        if guest:
            expires_at = connected_at + _guest_session_hours(config) * 60 * 60
        else:
            expires_at = None

        if isinstance(binding, dict) and not _receiver_binding_matches(binding, refresh=True):
            return jsonify({
                "error": "Spotify receiver changed before the profile could be linked",
                "code": "profile_changed",
                **_public_profile_context(),
            }), 409
        current = _receiver_identity_snapshot()
        if isinstance(binding, dict) and receiver_alias != current.get("alias"):
            return jsonify({
                "error": "The authorized Spotify account no longer matches the active receiver",
                "code": "receiver_account_mismatch",
            }), 409

        global _user_token, _user_token_expiry, _user_token_grant_id
        with _user_token_lock:
            profile = {
                "account_id": identity["account_id"],
                "display_name": identity["display_name"],
                "refresh_token": refresh_token,
                "kind": profile_kind,
                "connected_at": connected_at,
                "expires_at": expires_at,
                "authorized_at": authorized_at,
                "reauthorize_at": reauthorize_at,
                "scopes": _granted_scopes(
                    data.get("scope"), flow.get("requested_scopes") or _oauth_scopes(config, profile_kind)
                ),
                "receiver_aliases": [receiver_alias],
            }
            try:
                # A pre-profile grant has no trustworthy receiver binding. Keep
                # it quarantined until its own `/me.id` is verified by the
                # legacy migration path or an owner explicitly disconnects it.
                if isinstance(binding, dict):
                    committed_epoch = _persist_bound_profile_grant(
                        profile, receiver_alias, binding, clear_legacy=False
                    )
                    if not committed_epoch:
                        return jsonify({
                            "error": "Spotify receiver changed before profile publication",
                            "code": "profile_changed",
                            **_public_profile_context(),
                        }), 409
                else:
                    _persist_profile_grant(profile, receiver_alias, clear_legacy=False)
                    committed_epoch = None
            except (AliasCollisionError, ProfileLimitError) as error:
                code = "alias_collision" if isinstance(error, AliasCollisionError) else "profile_limit"
                return jsonify({"error": str(error), "code": code}), 409
            if guest:
                _forget_spins(identity["account_id"])
            _clear_user_caches(identity["account_id"])
            expiry = time.time() + _token_lifetime(data.get("expires_in"))
            grant_id = hashlib.sha256(refresh_token.encode()).hexdigest()
            _user_tokens[identity["account_id"]] = {
                "access_token": access_token,
                "expires_at": expiry,
                "grant_id": grant_id,
            }
            _user_token = access_token
            _user_token_expiry = expiry
            _user_token_grant_id = grant_id
            current = _receiver_identity_snapshot()
            if committed_epoch is not None:
                if not (
                    current["active"]
                    and current["alias"] == receiver_alias
                    and hmac.compare_digest(str(current["epoch"]), committed_epoch)
                ):
                    return jsonify({
                        "error": "Spotify receiver changed after profile publication",
                        "code": "profile_changed",
                        **_public_profile_context(),
                    }), 409
            elif current["active"] and current["alias"] == receiver_alias:
                _bump_receiver_epoch(current["epoch"])

        if committed_epoch and flow.get("pairing_id"):
            _pairing_receipts.set(committed_epoch, flow["pairing_id"])
        return redirect("/connect?auth=ok" + ("&kind=guest" if guest else ""))
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"OAuth callback failed: {e}")
        return jsonify({"error": "OAuth token exchange failed"}), 502


@app.route("/api/auth/owner", methods=["POST"])
def owner_login():
    """Exchange the configured owner token for a signed, HttpOnly session."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    expected = _owner_token()
    supplied = data.get("token", "")
    if not expected:
        return jsonify({"error": "Remote owner access is not configured"}), 503
    if _browser_would_drop_session_cookie():
        # Without this the correct token appears to work, then the page asks
        # for it again: browsers discard Secure cookies set over plain http.
        return jsonify({
            "error": "This page can't stay signed in over plain http because this display uses secure "
                     "sign-in cookies. Open Settings on the display's own screen instead.",
            "code": "https_required",
        }), 409
    if not supplied or not _same_secret(supplied, expected):
        return jsonify({"error": "Invalid owner token"}), 401
    session.pop("owner", None)  # legacy boolean sessions are intentionally revoked
    session["owner_token_binding"] = _owner_session_binding(str(expected))
    return jsonify({"status": "ok"})


@app.route("/api/auth/pairing", methods=["POST"])
@owner_required
def create_pairing_link():
    """Create a one-use household (or explicit bounded guest) OAuth link."""
    data = _request_json_object()
    if request.data and data is None:
        return jsonify({"error": "JSON object required"}), 400
    initial = _receiver_context()
    expected_epoch = data.get("profile_epoch") if data else initial["profile_epoch"]
    profile_kind = data.get("profile_kind", "household") if data else "household"
    if profile_kind not in ("household", "guest"):
        return jsonify({"error": "profile_kind must be household or guest"}), 400
    pairing_id = secrets.token_urlsafe(16)
    join_url = _new_pairing_url(
        expected_epoch=expected_epoch, profile_kind=profile_kind, pairing_id=pairing_id
    )
    context = _receiver_context()
    if context["profile_epoch"] != initial["profile_epoch"]:
        with _pairing_lock:
            if _kiosk_pairing.get("profile_epoch") == initial["profile_epoch"]:
                _pairing_tokens.pop(_kiosk_pairing.get("digest"), None)
                _kiosk_pairing.update({
                    "url": None,
                    "digest": None,
                    "expires_at": 0,
                    "profile_epoch": None,
                    "profile_kind": None,
                })
        raise ReceiverIdentityError(
            "Spotify receiver changed while creating the pairing link",
            code="profile_changed",
        )
    return jsonify({
        "join_url": join_url,
        "pairing_id": pairing_id,
        "expires_in": 10 * 60,
        "profile_epoch": context["profile_epoch"],
        "profile_kind": profile_kind,
    })


@app.route("/api/auth/status")
@owner_required
def auth_status():
    config = _prune_expired_profiles()
    store = _profile_store(config)
    context = _receiver_context(config)
    selected = _profile_by_id(
        context.get("account_id") or context.get("reauthorize_account_id"), config
    )
    profiles = []
    for account_id in sorted(store["profiles"]):
        stored = store["profiles"][account_id]
        profile = public_profile(stored)
        if profile:
            profile["reauth_required"] = _grant_reauthorization_due(stored)
            profiles.append(profile)
    return jsonify({
        "owner": True,
        "spotify_connected": bool(profiles or _legacy_grant(config)),
        "session_kind": selected.get("kind") if selected else None,
        "expires_at": selected.get("expires_at") if selected else None,
        "authorized_at": selected.get("authorized_at") if selected else None,
        "reauthorize_at": selected.get("reauthorize_at") if selected else None,
        "reauth_required": bool(context.get("reauth_required")),
        "legacy_grant_pending": bool(_legacy_grant(config)),
        "pairing": _phone_pairing_configuration(config),
        "profiles": profiles,
        **_public_profile_context(context, include_name=True),
    })


@app.route("/api/auth/disconnect", methods=["POST"])
@owner_required
def auth_disconnect():
    data = _request_json_object()
    if request.data and data is None:
        return jsonify({"error": "JSON object required"}), 400
    account_id = data.get("account_id") if data else None
    if account_id is not None and normalize_identifier(account_id) is None:
        return jsonify({"error": "Invalid account_id"}), 400
    with _receiver_command_lock:
        _disconnect_user_account(account_id=account_id)
    session.pop("spotify_oauth", None)
    session.pop("oauth_pairing", None)
    return "", 204


@app.route("/api/owner/overview")
@owner_required
def owner_overview():
    """Owner-facing readiness without exposing credentials or private music."""
    config = load_config()
    available, playing = read_go_librespot_state()
    context = _receiver_context(config)
    grant = _profile_by_id(
        context.get("account_id") or context.get("reauthorize_account_id")
        or context.get("expired_account_id"), config
    ) or {}
    expired = bool(grant and _grant_is_expired(grant))
    connected = bool(grant and context["profile_state"] == "linked")
    public_url = None
    oauth_error = None
    try:
        public_url = get_oauth_public_base_url(config)
        get_oauth_redirect_uri(config)
    except OAuthOriginError as error:
        oauth_error = str(error)
    if not config.get("client_id") or not config.get("client_secret"):
        oauth_error = "Spotify connection is not configured yet. Add the app credentials in device setup."
    configuration = config_status()
    if not configuration["ok"]:
        oauth_error = "Device configuration needs repair before Spotify can connect."
    wled = config.get("wled") or {}
    device_count = len(_wled_config_devices(wled))
    enabled = bool(wled.get("enabled", False))
    ready = oauth_error is None
    pairing = _phone_pairing_configuration(config)
    pairing_ready = ready and pairing["configured"] and bool(context.get("receiver_alias"))
    pairing_error = oauth_error
    if not pairing_error and not pairing["configured"]:
        pairing_error = "Phone pairing needs a configured public HTTPS address and Spotify callback."
    elif not pairing_error and not context.get("receiver_alias"):
        pairing_error = "Play on Pi Display from Spotify before linking a library."
    if not available:
        receiver_label = "Receiver unavailable"
    elif playing:
        receiver_label = "Playing on Pi Display" if playing.get("is_playing") or playing.get("is_buffering") else "Paused on Pi Display"
    else:
        receiver_label = "Ready for Spotify Connect"
    return jsonify({
        "owner": True,
        "local_kiosk": _backlight_request_is_trusted_local(),
        "last_linked_pairing_id": _pairing_receipts.get(context["profile_epoch"]) if connected else None,
        "guest_session_hours": _guest_session_hours(config),
        "remote_owner_configured": bool(_owner_token()),
        **_public_profile_context(context, include_name=True),
        "account": {
            "connected": connected,
            "account_id": grant.get("account_id"),
            "display_name": grant.get("display_name"),
            "kind": grant.get("kind") if grant else None,
            "expires_at": grant.get("expires_at"),
            "expired": bool(expired),
            "reauth_required": bool(context.get("reauth_required")),
            "reauthorize_at": grant.get("reauthorize_at"),
            "profile_count": len(_profile_store(config)["profiles"]),
            **_public_profile_context(context),
        },
        "oauth": {
            "ready": ready,
            "public_url": public_url,
            "login_url": f"{public_url}/login" if ready else None,
            "pairing_ready": pairing_ready,
            "reason": pairing_error,
            "error": pairing_error,
        },
        "health": {
            "ok": bool(available and configuration["ok"]),
            "summary": "Device configuration needs attention" if not configuration["ok"] else receiver_label,
            "receiver": {"available": available, "active": playing is not None, "label": receiver_label},
            "configuration": {"ok": configuration["ok"], "label": "Configuration ready" if configuration["ok"] else "Configuration needs repair"},
            "lighting": {
                "enabled": enabled,
                "configured_devices": device_count,
                "label": f"{device_count} light{'s' if device_count != 1 else ''} added" if enabled and device_count else "Lighting off" if not enabled else "No lights added",
            },
            "uptime_seconds": round(max(0, time.time() - _started_at)),
        },
    })


# ── API routes ───────────────────────────────────────────────

def _handover_profile(config):
    """Return (account_id, profile, error response) for the configured handover."""
    settings = config.get("spotify_handover") or {}
    account_id = settings.get("account_id") if isinstance(settings, dict) else None
    if not account_id:
        return None, None, (jsonify(error="Spotify handover is not configured"), 409)
    profile = _profile_by_id(account_id)
    if not profile or profile.get("kind") != "household":
        return account_id, None, (
            jsonify(error="Configure a linked household account for Spotify handover"), 409)
    if not set(PLAYBACK_SCOPES).issubset(profile.get("scopes", [])):
        return account_id, None, (
            jsonify(error="Link Spotify again to allow playback handover"), 409)
    return account_id, profile, None


@app.route("/api/playback/transfer/preflight", methods=["POST"])
@owner_required
def preflight_playback_transfer():
    """Prove the household grant works before the voice helper evicts anyone.

    This deliberately does not depend on who is using the receiver: it runs
    while a guest may still be playing, and only validates the configured
    account. No token or library data is returned.
    """
    account_id, _profile, error = _handover_profile(load_config())
    if error:
        return error
    if not _profile_access_token(account_id, lambda: True):
        return jsonify(error="Spotify authorization is unavailable; check the linked account"), 503
    return jsonify(status="ok", action="preflight")


# A freshly restarted receiver reports its username slightly before Spotify
# lists it as a Connect device, so an early transfer can answer 404.
TRANSFER_DEVICE_ATTEMPTS = 6
TRANSFER_DEVICE_RETRY_SECONDS = 1.5


@app.route("/api/playback/transfer", methods=["POST"])
@owner_required
def transfer_playback_to_display():
    """Move the configured household account's existing Spotify queue here.

    The voice bridge restores that account's receiver login first. Never infer
    the account from the last guest or start a new URI/playlist as a fallback.

    Failures after Spotify may have acted carry `accepted: true`, so the
    helper never rolls the receiver back underneath music that is starting.
    """
    account_id, _profile, error = _handover_profile(load_config())
    if error:
        return error
    read_go_librespot_state()
    context = _receiver_context()
    if context.get("account_id") != account_id or not context.get("receiver_alias"):
        return jsonify(error="The receiver must be connected to the configured Spotify account"), 409
    token = get_user_token(account_id, context["profile_epoch"])
    if not token:
        return jsonify(error="Spotify authorization is unavailable; check the linked account", accepted=False), 503
    headers = {"Authorization": f"Bearer {token}"}
    accepted = False
    try:
        receiver = _http.get(f"{GO_LIBRESPOT_API_BASE}/status", timeout=2)
        status = receiver.json() if receiver.status_code == 200 else {}
        device_id = status.get("device_id")
        if status.get("username") != context["receiver_alias"] or not device_id:
            return jsonify(error="Spotify receiver changed during handover; try again"), 409
        for attempt in range(TRANSFER_DEVICE_ATTEMPTS):
            # Re-check each time: a guest may take the receiver between tries.
            if not _profile_epoch_matches(account_id, context["profile_epoch"]):
                return jsonify(error="Spotify account changed during handover; try again"), 409
            accepted = True  # a timed-out PUT may still have been carried out
            result = _http.put(f"{SPOTIFY_API_BASE}/me/player", headers=headers,
                               json={"device_ids": [device_id], "play": True}, timeout=8)
            accepted = result.status_code in (200, 204)
            if result.status_code != 404 or attempt == TRANSFER_DEVICE_ATTEMPTS - 1:
                break
            time.sleep(TRANSFER_DEVICE_RETRY_SECONDS)
        if result.status_code not in (200, 204):
            return jsonify(error="Spotify could not transfer playback", upstream_status=result.status_code, accepted=False), 502
        # Acceptance is asynchronous. Confirm the actual destination before
        # telling the voice assistant it worked; do not restart a playlist.
        for _ in range(8):
            try:
                current = _http.get(f"{SPOTIFY_API_BASE}/me/player", headers=headers, timeout=3)
                playback = current.json() if current.status_code == 200 else {}
            except (requests.RequestException, ValueError):
                playback = {}  # one dropped check says nothing about the music
            if (playback.get("device") or {}).get("id") == device_id and playback.get("is_playing"):
                return jsonify(status="ok", action="transfer", device=status.get("device_name", "Pi Display"))
            time.sleep(0.5)
        return jsonify(error="Spotify accepted the handover but playback was not confirmed; try again", accepted=True), 504
    except (requests.RequestException, ValueError, AttributeError):
        return jsonify(error="Spotify handover is temporarily unavailable", accepted=accepted), 503


@app.route("/api/now-playing")
def now_playing():
    """Return current playback state from the local Spotify Connect receiver."""
    state, available = read_playback_state_with_availability()
    context = _receiver_context()
    if state is None:
        if not available:
            response = jsonify({
                "error": "Playback receiver unavailable",
                **_public_profile_context(context),
            })
            response.status_code = 503
            response.headers["X-Spotify-Profile-State"] = context["profile_state"]
            response.headers["X-Spotify-Profile-Epoch"] = context["profile_epoch"] or ""
            return response
        response = Response(status=204)
        response.headers["X-Spotify-Profile-State"] = context["profile_state"]
        response.headers["X-Spotify-Profile-Epoch"] = context["profile_epoch"] or ""
        return response  # No content — nothing playing
    attach_album_extras(state)
    state.update(_public_profile_context(context))
    return jsonify(state)


@app.route("/api/health")
def health():
    """Return local receiver and fallback event health for troubleshooting."""
    go_available, go_state = read_go_librespot_state()
    state, state_path, state_error = _read_legacy_state_file()
    configuration = config_status()
    pairing_config = _phone_pairing_configuration()
    public_pairing = {"configured": pairing_config["configured"]}

    if state is None:
        healthy = go_available and configuration["ok"]
        payload = {
            "ok": healthy,
            "status": "config_error" if not configuration["ok"] else "healthy" if go_available else "unavailable",
            "config": configuration,
            "pairing": public_pairing,
            "go_librespot": {
                "available": go_available,
                "active": go_state is not None,
            },
            "raspotify_state": {
                "ok": False,
                "reason": state_error,
                "path": state_path,
            },
        }
        return jsonify(payload), 200 if healthy else 503

    timestamp = state.get("timestamp") or 0
    age = max(0, time.time() - timestamp) if timestamp else None
    event = state.get("event", "")
    is_playing = bool(state.get("is_playing", False))
    usable = bool(state.get("track_id")) and event not in STOPPED_IDLE_EVENTS
    stale_reason = None
    if age is None:
        usable = False
        stale_reason = "missing_timestamp"
    elif not is_playing and age > PAUSED_IDLE_AFTER_SECONDS:
        usable = False
        stale_reason = "paused_state_too_old"
    elif is_playing:
        try:
            duration = max(0, int(state.get("duration_ms") or 0))
            position = max(0, int(state.get("position_ms") or 0))
        except (TypeError, ValueError):
            duration = position = 0
        if duration and age * 1000 > max(0, duration - position) + END_OF_TRACK_GRACE_SECONDS * 1000:
            usable = False
            stale_reason = "past_expected_track_end"
        elif not duration and age > PLAYING_UNKNOWN_DURATION_STALE_SECONDS:
            usable = False
            stale_reason = "playing_state_too_old"

    playback_healthy = go_available or usable
    healthy = playback_healthy and configuration["ok"]
    payload = {
        "ok": healthy,
        "status": "config_error" if not configuration["ok"] else "healthy" if healthy else "stale",
        "config": configuration,
        "pairing": public_pairing,
        "go_librespot": {
            "available": go_available,
            "active": go_state is not None,
        },
        "raspotify_state": {
            "ok": usable,
            "present": True,
            "path": state_path,
            "event": event,
            "track_id": state.get("track_id"),
            "is_playing": is_playing,
            "position_ms": state.get("position_ms"),
            "duration_ms": state.get("duration_ms"),
            "volume_percent": state.get("volume_percent"),
            "age_seconds": None if age is None else round(age, 1),
            "stale_reason": stale_reason,
        },
    }
    return jsonify(payload), 200 if healthy else 503


@app.route("/api/control/<action>", methods=["POST"])
def control(action):
    """Control playback (next, previous, play-pause)."""
    if action not in ("next", "previous", "play-pause"):
        return jsonify({"error": "Invalid action"}), 400
    ok, msg = control_playback(action)
    if ok:
        return _command_response(msg)
    status = 503 if "unavailable" in msg.lower() or "no active" in msg.lower() else 502
    return jsonify({"error": msg}), status


@app.route("/api/control/seek", methods=["POST"])
def control_seek():
    """Seek within the current track (kiosk twist gesture)."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    try:
        if isinstance(data.get("position_ms"), bool):
            raise ValueError
        position_ms = max(0, int(data.get("position_ms")))
    except (TypeError, ValueError):
        return jsonify({"error": "position_ms required"}), 400

    try:
        resp = _http.post(
            f"{GO_LIBRESPOT_API_BASE}/player/seek",
            json={"position": position_ms},
            timeout=2.5,
        )
    except requests.RequestException as e:
        if _command_may_have_run(e):
            return _command_response(COMMAND_UNCONFIRMED, position_ms=position_ms)
        return jsonify({"error": f"Local player API unavailable: {e}"}), 503
    if resp.status_code == 204:
        return jsonify({"error": "No active local player session"}), 503
    if resp.status_code == 200:
        return jsonify({"status": "ok", "position_ms": position_ms})
    return jsonify({"error": f"Local player API error: {resp.status_code}"}), 502


@app.route("/api/control/volume", methods=["POST"])
def control_volume():
    """Set playback volume by percent (kiosk fader/pinch gestures)."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    try:
        if isinstance(data.get("percent"), bool):
            raise ValueError
        percent = max(0, min(100, int(data.get("percent"))))
    except (TypeError, ValueError):
        return jsonify({"error": "percent required"}), 400

    # Translate percent to go-librespot volume steps.
    steps_max = 100
    try:
        status = _http.get(f"{GO_LIBRESPOT_API_BASE}/status", timeout=1.5)
        if status.status_code == 200:
            status_payload = status.json()
            if isinstance(status_payload, dict):
                steps_max = max(1, min(65535, int(status_payload.get("volume_steps") or 100)))
    except (requests.RequestException, TypeError, ValueError, OverflowError):
        pass

    try:
        resp = _http.post(
            f"{GO_LIBRESPOT_API_BASE}/player/volume",
            json={"volume": int(round(percent / 100 * steps_max))},
            timeout=2.5,
        )
    except requests.RequestException as e:
        if _command_may_have_run(e):
            return _command_response(COMMAND_UNCONFIRMED, percent=percent)
        return jsonify({"error": f"Local player API unavailable: {e}"}), 503
    if resp.status_code == 204:
        return jsonify({"error": "No active local player session"}), 503
    if resp.status_code == 200:
        return jsonify({"status": "ok", "percent": percent})
    return jsonify({"error": f"Local player API error: {resp.status_code}"}), 502


# ── Interdimensional Radio ──
# The radio is Suno in its own Chromium. Its user service conflicts with the
# kiosk's, so starting it closes this display and closing it brings this back.
RADIO_SERVICE = "spotify-radio.service"
RADIO_EXTENSION_ORIGIN = "chrome-extension://acbplehgpcnffclejnhphfkffgpeaoic"
_RADIO_PLAYLIST = re.compile(r"https://suno\.com/playlist/[0-9a-f-]{36}")
RADIO_EXTENSION_PATHS = ("/api/radio/playlist", "/api/radio/ratings")
_RADIO_SONG = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_radio_ratings_lock = threading.Lock()
_radio_interrupted_spotify = threading.Event()


def _radio_playlist_url():
    url = load_config().get("radio", {}).get("playlist_url")
    return url if isinstance(url, str) and _RADIO_PLAYLIST.fullmatch(url) else None


def _player_command(name):
    try:
        return _http.post(f"{GO_LIBRESPOT_API_BASE}/player/{name}", timeout=2.5).status_code == 200
    except requests.RequestException:
        return False


def _sound_device_is_free():
    for status in Path("/proc/asound").glob("card*/pcm*p/sub*/status"):
        try:
            if status.read_text().strip() != "closed":
                return False
        except OSError:
            continue
    return True


def _resume_spotify_after_radio():
    # The sound server holds the output for a few seconds after the radio.
    deadline = time.monotonic() + 15
    while not _sound_device_is_free() and time.monotonic() < deadline:
        time.sleep(0.5)
    state, available = read_playback_state_with_availability()
    if available and state and not state.get("is_playing"):
        _player_command("resume")


@app.post("/api/radio/start")
def radio_start():
    """Swap the kiosk for the radio. Only the display itself may do this."""
    if not _backlight_request_is_trusted_local():
        return jsonify({"error": "The radio is only available on the display"}), 403
    if not _radio_playlist_url():
        return jsonify({"error": "No radio playlist is configured"}), 409

    state, _available = read_playback_state_with_availability()
    interrupted = bool(state and state.get("is_playing"))
    if interrupted and not _player_command("pause"):
        return jsonify({"error": "Spotify did not pause"}), 502
    if interrupted:
        _radio_interrupted_spotify.set()
    try:
        subprocess.run(
            ["systemctl", "--user", "start", "--no-block", RADIO_SERVICE],
            check=True, capture_output=True, timeout=5,
            env={**os.environ, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"},
        )
    except (OSError, subprocess.SubprocessError) as error:
        app.logger.error("Radio did not start: %s", error)
        if interrupted:
            _radio_interrupted_spotify.clear()
            _player_command("resume")
        return jsonify({"error": "The radio did not start"}), 503
    return jsonify({"status": "starting"}), 202


@app.post("/api/radio/playlist")
def radio_playlist():
    """Keep the playlist chosen on the radio screen for next time."""
    if not _backlight_request_is_trusted_local():
        return jsonify({"error": "The radio is only available on the display"}), 403
    url = (_request_json_object() or {}).get("playlist_url")
    if not isinstance(url, str) or not _RADIO_PLAYLIST.fullmatch(url):
        return jsonify({"error": "That is not a Suno playlist"}), 400
    update_config(lambda config: config.setdefault("radio", {}).update(playlist_url=url))
    return jsonify({"status": "ok"})


def _radio_ratings():
    try:
        with open(RADIO_RATINGS_FILE, encoding="utf-8") as ratings:
            return json.load(ratings)
    except FileNotFoundError:
        return {}


@app.route("/api/radio/ratings", methods=["GET", "POST"])
def radio_ratings():
    """Songs marked love or ehhh; scripts/radio_feedback.py reads them back."""
    if not _backlight_request_is_trusted_local():
        return jsonify({"error": "The radio is only available on the display"}), 403
    if request.method == "GET":
        return jsonify({song: entry["rating"] for song, entry in _radio_ratings().items()})
    body = _request_json_object() or {}
    song, title, rating = body.get("song"), body.get("title"), body.get("rating")
    if (not isinstance(song, str) or not _RADIO_SONG.fullmatch(song) or not isinstance(title, str)
            or rating not in ("love", "ehhh", None)):
        return jsonify({"error": "That is not a song rating"}), 400
    with _radio_ratings_lock:
        # A damaged file raises here, so it is never replaced by a new one.
        ratings = _radio_ratings()
        ratings.pop(song, None)
        if rating:
            ratings[song] = {"title": title[:200], "rating": rating, "rated_at": int(time.time())}
        _atomic_write_json(RADIO_RATINGS_FILE, ratings)
    return jsonify({"status": "ok"})


@app.post("/api/radio/finished")
def radio_finished():
    """Called by the radio service as it closes."""
    if not _backlight_request_is_trusted_local():
        return jsonify({"error": "The radio is only available on the display"}), 403
    if _radio_interrupted_spotify.is_set():
        _radio_interrupted_spotify.clear()
        threading.Thread(target=_resume_spotify_after_radio, daemon=True).start()
    return jsonify({"status": "ok"})


@app.route("/api/backlight", methods=["GET", "POST"])
def backlight():
    """Read or request safe HID backlight state for the local kiosk.

    POST is deliberately loopback-only: unlike playback controls, changing the
    physical panel is not a LAN/API feature.  Accepted bodies are exactly one
    of ``{"percent": 0..100}`` or ``{"mode": "idle"|"active"}``; raw HID
    fields and device paths never cross this boundary.
    """
    if request.method == "GET":
        return jsonify(_get_backlight_controller().status(refresh=True))

    if not _backlight_request_is_trusted_local():
        return jsonify({"error": "Backlight control is only available to the local kiosk"}), 403

    data = _request_json_object()
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object required"}), 400
    allowed_keys = {"percent", "mode"}
    if set(data) - allowed_keys or ("percent" in data) == ("mode" in data):
        return jsonify({"error": "Provide exactly one of percent or mode"}), 400

    controller = _get_backlight_controller()
    try:
        if "percent" in data:
            state = controller.set_percent(data["percent"])
        elif data["mode"] == "idle":
            state = controller.set_idle()
        elif data["mode"] == "active":
            state = controller.set_active()
        else:
            return jsonify({"error": "mode must be idle or active"}), 400
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify(state)


@app.route("/api/idle/playlists")
def idle_playlists():
    """Return house playlists for the idle launcher."""
    owner = _is_owner_request()
    context = _maybe_migrate_legacy_profile(_receiver_context())
    payload = idle_launcher_payload(
        include_private=owner and context["profile_state"] == "linked",
        account_id=context.get("account_id"),
        profile_epoch=context["profile_epoch"],
    )
    if not _crate_context_is_current(context):
        context = _receiver_context()
        payload = idle_launcher_payload(include_private=False)
    pairing_error = None
    try:
        if context["profile_state"] == "linked":
            # A linked kiosk has no pairing prompt to show. Avoid minting a
            # second authorization URL that could broaden an explicit guest.
            join_url = None
        else:
            pairing_config = _phone_pairing_configuration()
            if not pairing_config["configured"]:
                raise OAuthOriginError(
                    f"Phone pairing unavailable ({pairing_config['reason']})"
                )
            public_join = f"{get_oauth_public_base_url()}/join"
            join_url = (
                _new_pairing_url(reuse=True, expected_epoch=context["profile_epoch"])
                if _backlight_request_is_trusted_local() else public_join
            )
    except (OAuthOriginError, ReceiverIdentityError):
        join_url = None
        pairing_error = "Spotify phone pairing is temporarily unavailable"
    if not _crate_context_is_current(context):
        previous_epoch = context["profile_epoch"]
        context = _receiver_context()
        payload = idle_launcher_payload(include_private=False)
        if context["profile_epoch"] != previous_epoch:
            with _pairing_lock:
                if _kiosk_pairing.get("profile_epoch") == previous_epoch:
                    _pairing_tokens.pop(_kiosk_pairing.get("digest"), None)
                    _kiosk_pairing.update({
                        "url": None,
                        "digest": None,
                        "expires_at": 0,
                        "profile_epoch": None,
                        "profile_kind": None,
                    })
            join_url = None
            pairing_error = "Spotify receiver changed; refresh to create a new pairing link"
    response = {
        "playlists": payload["playlists"],
        "title": payload["title"],
        # Only the kiosk itself can mint the one-use household authorization URL.
        # A remote unauthenticated caller sees the informational join page.
        "join_url": join_url,
        "pairing_error": pairing_error,
        **_public_profile_context(context, include_name=owner),
    }
    return jsonify(response)


@app.route("/api/crate")
@owner_required
def crate():
    """Sections of browsable music for the kiosk crate UI."""
    _prune_expired_profiles()
    revision = _vinyl_covers.revision
    response = jsonify(with_grid_covers(VINYLS_FILE, crate_payload()))
    response.headers["X-Vinyl-Grid"] = str(revision)
    return response


@app.post("/api/crate/refresh")
@owner_required
def refresh_crate():
    """Refresh the live account's library without clearing tokens or covers."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    context = _library_request_context(data.get("profile_epoch"))
    if context is None:
        return _profile_changed_response()
    with _crate_build_lock, _receiver_identity_lock:
        if not _crate_context_is_current(context):
            return _profile_changed_response()
        cache = _crate_cache_for(context["cache_key"])
        # Preserve useful rows while a replacement loads. A build started
        # before this explicit request must not mark the refresh complete.
        cache["refresh_serial"] = cache.get("refresh_serial", 0) + 1
        cache["refresh_requested"] = True
        cache["built_at"] = 0
    _rebuild_crate_async(context)
    if not _crate_context_is_current(context):
        return _profile_changed_response()
    return jsonify({"building": True, **_public_profile_context(context)}), 202


def _crate_item(payload, uri):
    """Find a collection in a server-built crate, never in client metadata."""
    if not isinstance(payload, dict):
        return None
    for section in payload.get("sections", []):
        for item in section.get("items", []):
            if item.get("uri") == uri:
                return item
    return None


def _library_request_context(supplied_epoch):
    # Reject an old browser selection before any token or metadata work.
    context = _receiver_context()
    if not isinstance(supplied_epoch, str) or not _same_secret(
        supplied_epoch, context["profile_epoch"]
    ):
        return None
    return context


def _library_collection(uri, context):
    _prune_expired_profiles()
    with _crate_build_lock:
        generation = {
            "context": context, "value": _crate_generation(context),
            "cache": _crate_cache_for(context["cache_key"]),
        }
    payload = crate_payload(context)
    return _crate_item(payload, uri), generation


def _library_tracks(album_id, tracks=None):
    """Keep detail responses and track authorization small and type-safe."""
    if tracks is None:
        tracks = lookup_album_tracks(album_id)
    if not isinstance(tracks, list):
        return []

    def number(value, default, maximum):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return default
        return max(0, min(maximum, int(value)))

    result = []
    for track in tracks[:MAX_LIBRARY_TRACKS]:
        if not isinstance(track, dict):
            continue
        uri = track.get("uri")
        if not isinstance(uri, str) or not LIBRARY_TRACK_URI.fullmatch(uri):
            continue
        name = track.get("name")
        result.append({
            "number": number(track.get("number"), len(result) + 1, 9999),
            "disc": number(track.get("disc"), 1, 999),
            "name": name[:500] if isinstance(name, str) and name else "Untitled track",
            "duration_ms": number(track.get("duration_ms"), 0, 24 * 60 * 60 * 1000),
            "uri": uri,
        })
    return result


def _submit_album_detail_read(fn, album_id):
    slots = _album_detail_slots
    if not slots.acquire(blocking=False):
        return None
    try:
        future = _album_detail_executor.submit(fn, album_id)
    except RuntimeError:
        slots.release()
        return None
    future.add_done_callback(lambda _future: slots.release())
    return future


def _library_detail_reads(album_id):
    """Read tracks and optional facts concurrently with a bounded response wait.

    A slow label/date lookup must not hold a ready track list for its full HTTP
    timeout. Late jobs may still warm the public catalog caches, but hold their
    pool permit until completion; repeated taps cannot pile up background work.
    """
    deadline = time.monotonic() + ALBUM_DETAIL_TIMEOUT_SECONDS
    raw_tracks = _album_tracks_cache.get(album_id)
    album = _album_cache.get(album_id)
    track_future = _submit_album_detail_read(lookup_album_tracks, album_id) if raw_tracks is None else None
    metadata_future = (
        _submit_album_detail_read(lookup_album, album_id)
        if album is None and (raw_tracks is not None or track_future is not None) else None
    )

    def completed(future, timeout, fallback):
        if future is None:
            return fallback
        try:
            return future.result(timeout=max(0, timeout))
        except concurrent.futures.TimeoutError:
            future.cancel()  # only queued work can be cancelled; running work stays bounded
        except Exception as error:
            print(f"Album detail lookup failed for {album_id}: {error}")
        return fallback

    if raw_tracks is None:
        raw_tracks = completed(track_future, deadline - time.monotonic(), [])
    tracks = _library_tracks(album_id, raw_tracks if isinstance(raw_tracks, list) else [])
    if album is None:
        album = completed(metadata_future, min(ALBUM_DETAIL_METADATA_GRACE_SECONDS, deadline - time.monotonic()), {})
    return tracks, _album_metadata_with_tracks(album, tracks)


def _library_account_changed(generation):
    context = generation["context"]
    if (
        generation["value"] != _crate_generation(context)
        or generation["cache"] is not _crate_caches.get(context["cache_key"])
        or not _crate_context_is_current(context)
    ):
        return _profile_changed_response()
    return None


def _local_play_response(uri, track_uri=None):
    ok, msg = play_uri_local(uri, skip_to_uri=track_uri) if track_uri else play_uri_local(uri)
    if ok:
        return _command_response(msg, **_public_profile_context())
    status = 503 if "unavailable" in msg.lower() or "not ready" in msg.lower() else 502
    return jsonify({"error": msg}), status


@app.route("/api/library/item")
@owner_required
def library_item():
    """Explore an authorized crate collection without changing playback."""
    uri = request.args.get("uri", "")
    match = LIBRARY_COLLECTION_URI.fullmatch(uri)
    if not match:
        return jsonify({"error": "Choose an album or playlist from Browse"}), 400
    context = _library_request_context(request.args.get("profile_epoch"))
    if context is None:
        return _profile_changed_response()
    item, generation = _library_collection(uri, context)
    with _crate_build_lock:
        changed = _library_account_changed(generation)
        if changed:
            return changed
    if item is None:
        return jsonify({"error": "This collection is no longer in Browse. Refresh and choose again."}), 400
    kind, collection_id = match.groups()
    tracks, album_metadata = _library_detail_reads(collection_id) if kind == "album" else ([], {})
    _prune_expired_profiles()
    with _crate_build_lock:
        changed = _library_account_changed(generation)
        if changed:
            return changed
        # Only presentation fields belong in the browser; future crate fields
        # must not accidentally expose account data through the detail route.
        detail = {key: item[key] for key in ("id", "title", "subtitle", "uri", "image", "accent") if key in item}
        extra = {}
        if kind == "album" and request.args.get("pressing") == "1":
            extra["pressing"] = longplay.pressing(sys.modules[__name__], uri, tracks, album_metadata)
        return jsonify({
            **extra,
            "item": detail,
            "kind": kind,
            "album_metadata": album_metadata,
            "tracks": tracks,
            "tracks_status": "playlist" if kind == "playlist" else "ready" if tracks else "unavailable",
            "message": "Play this playlist here, or browse its individual tracks in Spotify." if kind == "playlist" else None if tracks else "Track list is unavailable right now. You can still play the album, or try again.",
            **_public_profile_context(context),
        })


@app.route("/api/library/play", methods=["POST"])
@owner_required
def library_play():
    """Play a crate collection, optionally starting at a verified album track."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    uri = data.get("uri")
    match = LIBRARY_COLLECTION_URI.fullmatch(uri) if isinstance(uri, str) else None
    if not match:
        return jsonify({"error": "Choose an album or playlist from Browse"}), 400
    track_uri = data.get("track_uri")
    if "track_uri" in data and (
        not isinstance(track_uri, str) or not LIBRARY_TRACK_URI.fullmatch(track_uri) or match.group(1) != "album"
    ):
        return jsonify({"error": "Choose a track from the selected album"}), 400
    context = _library_request_context(data.get("profile_epoch"))
    if context is None:
        return _profile_changed_response()
    item, generation = _library_collection(uri, context)
    with _crate_build_lock:
        changed = _library_account_changed(generation)
        if changed:
            return changed
    if item is None:
        return jsonify({"error": "This collection is no longer in Browse. Refresh and choose again."}), 400
    tracks = None
    if item.get("playable") is False:
        return jsonify({"error": item.get("availability_note", "This album is unavailable on Spotify.")}), 409
    if track_uri:
        tracks = _library_tracks(match.group(2))
    _prune_expired_profiles()
    with _crate_build_lock:
        changed = _library_account_changed(generation)
        if changed:
            return changed
    if track_uri:
        if not tracks:
            return jsonify({"error": "Track list is unavailable. Try playing the whole album."}), 503
        if track_uri not in {track["uri"] for track in tracks}:
            return jsonify({"error": "Track is not on the selected album"}), 400
    # Serialize the short local receiver request against account disconnect, so
    # old account details cannot start playback afterward. A slow receiver must
    # not hold up status reads, so their locks cover only the check.
    with _receiver_command_lock:
        with _crate_build_lock, _receiver_identity_lock:
            changed = _library_account_changed(generation)
        return changed or _local_play_response(uri, track_uri)


@app.route("/api/library/queue", methods=["POST"])
@owner_required
def library_queue():
    """Append a browsable album in track order, without interrupting playback."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    uri = data.get("uri")
    match = LIBRARY_COLLECTION_URI.fullmatch(uri) if isinstance(uri, str) else None
    if not match or match.group(1) != "album":
        return jsonify({"error": "Choose an album from Browse"}), 400
    context = _library_request_context(data.get("profile_epoch"))
    if context is None:
        return _profile_changed_response()
    item, generation = _library_collection(uri, context)
    with _crate_build_lock:
        changed = _library_account_changed(generation)
        if changed:
            return changed
    if item is None:
        return jsonify({"error": "This album is no longer in Browse. Refresh and choose again."}), 400
    if item.get("playable") is False:
        return jsonify({"error": item.get("availability_note", "This album is unavailable on Spotify.")}), 409
    # Only one album may be appended at a time so concurrent taps cannot
    # interleave two records. A failed/partial request is never retried here.
    if not _library_queue_lock.acquire(blocking=False):
        return jsonify({"error": "Another album is being queued. Please wait."}), 409
    queued, failure = 0, None
    try:
        tracks = _library_tracks(match.group(2))
        with _crate_build_lock:
            changed = _library_account_changed(generation)
            if changed:
                return changed
        if not tracks:
            return jsonify({"error": "Track list is unavailable. Try again when tracks have loaded."}), 503
        if "confirmation" in data:
            if not longplay.claim_confirmation(data["confirmation"], context["profile_epoch"]):
                return jsonify(error="Check the queue before sending again.", code="check_queue"), 409
        deadline = time.monotonic() + LIBRARY_QUEUE_BUDGET_SECONDS
        for track in tracks:
            if time.monotonic() >= deadline:
                failure = "Queueing took too long. Check the queue in Spotify before adding this album again."
                break
            _prune_expired_profiles()
            # Handoffs/disconnects can proceed between tracks; they stop the
            # next append before it can affect a different listener's queue.
            with _receiver_command_lock:
                with _crate_build_lock, _receiver_identity_lock:
                    changed = _library_account_changed(generation)
                if changed:
                    return changed
                ok, message = _queue_uri_local(track["uri"])
            if not ok:
                failure = message
                break
            queued += 1
        if not queued and failure != QUEUE_UNCONFIRMED:
            return jsonify({"error": failure or "Nothing was queued", "queued": 0, "of": len(tracks)}), 503
        return jsonify({
            "status": "partial" if failure else "ok",
            "queued": queued, "of": len(tracks), "message": failure,
            **_public_profile_context(context),
        }), 200 if queued else 202
    finally:
        _library_queue_lock.release()


@app.route("/api/idle/play", methods=["POST"])
def idle_play():
    """Start playback from a crate / idle launcher card."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    uri = data.get("uri", "")
    if not isinstance(uri, str):
        return jsonify({"error": "uri must be a string"}), 400
    supplied_epoch = data.get("profile_epoch")
    context = _maybe_migrate_legacy_profile(_receiver_context())
    if not isinstance(supplied_epoch, str) or not _same_secret(
        supplied_epoch, context["profile_epoch"]
    ):
        return _profile_changed_response(context)
    owner = _is_owner_request()
    if owner:
        with _receiver_command_lock:
            with _crate_build_lock, _receiver_identity_lock:
                cache = _crate_caches.get(context["cache_key"])
                generation = {"context": context, "value": _crate_generation(context), "cache": cache}
                cached_item = _crate_item(cache["payload"], uri) if cache else None
                fresh = bool(cache and time.time() - cache["built_at"] < 120 and cached_item)
                if fresh and cached_item.get("playable") is False:
                    return jsonify({"error": cached_item.get("availability_note", "This album is unavailable on Spotify.")}), 409
                changed = _library_account_changed(generation) if fresh else None
            if fresh:
                return changed or _local_play_response(uri)
    allowed = {
        item["uri"] for item in idle_launcher_payload(
            include_private=owner and context["profile_state"] == "linked",
            account_id=context.get("account_id"),
            profile_epoch=context["profile_epoch"],
        )["playlists"]
    }
    if owner:
        crate = crate_payload(context)
        if crate.get("profile_epoch") != supplied_epoch:
            return _profile_changed_response()
        for section in crate["sections"]:
            allowed.update(item["uri"] for item in section["items"] if item.get("playable") is not False)
    if uri not in allowed:
        return jsonify({"error": "Playlist is not configured for this display"}), 400

    if not _crate_context_is_current(context):
        return _profile_changed_response()

    ok, msg = play_uri_local(uri)
    if ok:
        return _command_response(msg)
    status = 503 if "unavailable" in msg.lower() or "not ready" in msg.lower() else 502
    return jsonify({"error": msg}), status


def _tracks_unavailable():
    return jsonify({"error": "Track list is unavailable right now. Try again in a moment."}), 503


@app.route("/api/album/tracks")
def album_tracks():
    """Tracklist for an album — defaults to whatever is playing now.

    Scoped to the current record: an explicit ?album_id must match what's on
    the platter, so this can't be used as an open Spotify metadata proxy.
    """
    playing = current_album_id()
    requested = request.args.get("album_id", "").strip()
    album_id = requested or playing
    if not album_id:
        return jsonify({"album_id": None, "tracks": []})  # not enriched yet
    if requested and requested != playing:
        # The artist shelf may browse the playing artist's other records —
        # still a bounded set, never an open metadata proxy.
        _aid, _aname, shelf = artist_shelf_albums()
        if requested not in {a["album_id"] for a in shelf}:
            return jsonify({"error": "Album is not currently playing"}), 409

    tracks = lookup_album_tracks(album_id)
    if tracks is None:
        return _tracks_unavailable()
    return jsonify({"album_id": album_id, "tracks": tracks})


@app.route("/api/album/play-track", methods=["POST"])
def album_play_track():
    """Play a track from the currently playing album, keeping album context.

    Only tracks that belong to the record on the platter are accepted, so the
    endpoint can't start arbitrary playback.
    """
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    track_uri = data.get("uri", "")
    if not isinstance(track_uri, str) or not track_uri.startswith("spotify:track:"):
        return jsonify({"error": "Invalid track URI"}), 400

    album_id = current_album_id()
    if not album_id:
        return jsonify({"error": "Nothing is playing"}), 409

    tracks = lookup_album_tracks(album_id)
    if tracks is None:
        return _tracks_unavailable()
    if track_uri not in {t["uri"] for t in tracks}:
        return jsonify({"error": "Track is not on the current album"}), 400

    ok, msg = play_uri_local(f"spotify:album:{album_id}", skip_to_uri=track_uri)
    if ok:
        return _command_response(msg)
    status = 503 if "unavailable" in msg.lower() or "not ready" in msg.lower() else 502
    return jsonify({"error": msg}), status


def current_artist():
    """(id, name) of the playing track's primary artist, or (None, "").

    Prefers ids already on the playback item; falls back to the enrichment
    cache, mirroring current_album_id(). Scopes the artist shelf."""
    state = read_playback_state()
    item = (state or {}).get("item") or {}
    candidates = list(item.get("artists") or [])
    track_id = item.get("id")
    cached = _track_cache.get(track_id) if track_id else None
    candidates.extend((cached or {}).get("artists") or [])
    for a in candidates:
        if isinstance(a, dict) and a.get("id"):
            return a["id"], a.get("name") or ""
    return None, ""


def artist_shelf_albums():
    """The playing artist's other records — the bounded set every artist-shelf
    endpoint validates against, so none of them becomes an open proxy."""
    artist_id, artist_name = current_artist()
    if not artist_id:
        return None, "", []
    playing_album = current_album_id()
    albums = []
    for item in fetch_artist_albums(artist_id, artist_name):
        album_id = item["uri"].rsplit(":", 1)[-1]
        if playing_album and album_id == playing_album:
            continue
        albums.append({
            "album_id": album_id,
            "uri": item["uri"],
            "title": item["title"],
            "subtitle": item["subtitle"],
            "image": item["image"],
        })
    return artist_id, artist_name, albums


@app.route("/api/artist/albums")
def artist_albums_route():
    """Other albums by the playing artist — fuels the tracklist's artist shelf."""
    artist_id, artist_name, albums = artist_shelf_albums()
    if not artist_id:
        return jsonify({"artist": None, "albums": []})
    return jsonify({"artist": {"id": artist_id, "name": artist_name}, "albums": albums})


@app.route("/api/artist/play", methods=["POST"])
def artist_play():
    """Put on one of the playing artist's other records, optionally starting
    from a given track. Accepts only albums on the current artist shelf."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    uri = data.get("uri", "")
    skip_to = data.get("skip_to_uri") or None
    if not isinstance(uri, str) or not uri.startswith("spotify:album:"):
        return jsonify({"error": "Invalid album URI"}), 400
    if skip_to is not None and (
        not isinstance(skip_to, str) or not skip_to.startswith("spotify:track:")
    ):
        return jsonify({"error": "Invalid track URI"}), 400
    _aid, _aname, shelf = artist_shelf_albums()
    if uri not in {a["uri"] for a in shelf}:
        return jsonify({"error": "Album is not on the artist shelf"}), 400
    tracks = lookup_album_tracks(uri.rsplit(":", 1)[-1]) if skip_to else []
    if tracks is None:
        return _tracks_unavailable()
    if skip_to and skip_to not in {t["uri"] for t in tracks}:
        return jsonify({"error": "Track is not on that album"}), 400
    ok, msg = play_uri_local(uri, skip_to_uri=skip_to)
    if ok:
        return _command_response(msg)
    status = 503 if "unavailable" in msg.lower() or "not ready" in msg.lower() else 502
    return jsonify({"error": msg}), status


def _queue_uri_local(track_uri):
    """Append one track to the receiver's play queue."""
    try:
        resp = _http.post(
            f"{GO_LIBRESPOT_API_BASE}/player/add_to_queue",
            json={"uri": track_uri},
            timeout=1.5,
        )
    except requests.RequestException as e:
        if _command_may_have_run(e):
            return False, QUEUE_UNCONFIRMED
        return False, f"Local player API unavailable: {e}"
    if resp.status_code == 200:
        return True, "ok"
    if resp.status_code == 204:
        return False, "Local player is not ready. Choose Pi Display in Spotify first."
    return False, f"Local player API error: {resp.status_code}"


@app.route("/api/control/queue", methods=["POST"])
def control_queue():
    """Stack a record (or a current-album track) to play next.

    Album URIs must sit on the artist shelf; track URIs must be on the record
    currently playing — the queue can't reach arbitrary catalogue."""
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    uri = data.get("uri", "")
    if not isinstance(uri, str):
        return jsonify({"error": "uri must be a string"}), 400

    # Take the session before metadata I/O. Older LAN clients may omit
    # profile_epoch, but a handoff during this request still invalidates it.
    epoch = _receiver_identity_snapshot()["epoch"]
    if "profile_epoch" in data and not _same_secret(data["profile_epoch"], epoch):
        return _profile_changed_response()

    if uri.startswith("spotify:album:"):
        _aid, _aname, shelf = artist_shelf_albums()
        if uri not in {a["uri"] for a in shelf}:
            return jsonify({"error": "Album is not on the artist shelf"}), 400
        found = lookup_album_tracks(uri.rsplit(":", 1)[-1])
        if found is None:
            return _tracks_unavailable()
        tracks = [t["uri"] for t in found]
        if not tracks:
            return jsonify({"error": "No tracks are available for this album"}), 502
    elif uri.startswith("spotify:track:"):
        album_id = current_album_id()
        found = lookup_album_tracks(album_id) if album_id else []
        if found is None:
            return _tracks_unavailable()
        if uri not in {t["uri"] for t in found}:
            return jsonify({"error": "Track is not on the current album"}), 400
        tracks = [uri]
    else:
        return jsonify({"error": "Invalid Spotify URI"}), 400

    # Shared with Explore's album queue so two records never interleave.
    if not _library_queue_lock.acquire(blocking=False):
        return jsonify({"error": "Another album is being queued. Please wait."}), 409
    queued = 0
    failure = None
    try:
        deadline = time.monotonic() + LIBRARY_QUEUE_BUDGET_SECONDS
        for track_uri in tracks:
            if time.monotonic() >= deadline:
                failure = "Queueing took too long. Check the queue in Spotify before adding this again."
                break
            # A disconnect can run between writes, as in library_queue().
            # Do not hold the identity lock across the receiver request.
            with _receiver_command_lock:
                if _receiver_identity_snapshot()["epoch"] != epoch:
                    return _profile_changed_response()
                ok, msg = _queue_uri_local(track_uri)
            if not ok:
                failure = msg  # partial stack: report what landed
                break
            queued += 1
    finally:
        _library_queue_lock.release()
    if failure == QUEUE_UNCONFIRMED:
        return _command_response(COMMAND_UNCONFIRMED, queued=queued, of=len(tracks), message=failure)
    if queued == 0:
        status = 503 if failure and "unavailable" in failure.lower() else 502
        return jsonify({"error": failure or "Nothing was queued"}), status
    if failure:
        return jsonify({"status": "partial", "queued": queued, "of": len(tracks), "message": failure})
    return jsonify({"status": "ok", "queued": queued, "of": len(tracks)})


@app.route("/api/info")
def info():
    """Return server info including the LAN URL."""
    ip = get_local_ip()
    return jsonify({"ip": ip, "port": SERVER_PORT, "url": f"http://{ip}:{SERVER_PORT}"})


def _playback_event_signal(state, receiver_available=True):
    item = (state or {}).get("item") or {}
    progress = int((state or {}).get("progress_ms") or 0)
    identity = item.get("id") or item.get("uri")
    if not identity and item.get("name"):
        artists = ",".join(str(a.get("name") or "") for a in (item.get("artists") or []))
        identity = f"local:{item.get('name')}:{artists}:{item.get('duration_ms') or 0}"
    return {
        "active": bool(identity),
        "track_id": identity,
        "is_playing": bool((state or {}).get("is_playing", False)),
        "is_buffering": bool((state or {}).get("is_buffering", False)),
        # The UI interpolates progress locally; a 10s bucket detects lost
        # handoffs/seeks without recreating the old two-second poll load.
        "progress_bucket": progress // 10000,
        "receiver_available": bool(receiver_available),
        **_public_profile_context(),
    }


def _ensure_event_monitor():
    global _event_monitor_started
    with _event_condition:
        if _event_monitor_started:
            return
        _event_monitor_started = True

    def monitor():
        global _event_version, _event_signal
        previous = object()
        while True:
            try:
                epoch = _receiver_identity_snapshot()["epoch"]
                state, available = read_playback_state_with_availability()
                signal = _playback_event_signal(state, receiver_available=available)
            except Exception as e:
                print(f"Playback event monitor error: {e}")
                time.sleep(1)
                continue
            signature = tuple(sorted(signal.items()))
            if signature != previous:
                previous = signature
                with _event_condition:
                    _event_version += 1
                    _event_signal = {"version": _event_version, **signal}
                    _event_condition.notify_all()
            try:
                _record_current_spin(state, epoch)
            except Exception as e:
                print(f"Could not record the current album: {e}")
            time.sleep(1)

    threading.Thread(target=monitor, name="playback-events", daemon=True).start()


@app.route("/api/events")
def events():
    """SSE playback-change signals; clients refetch /api/now-playing."""
    local = _backlight_request_is_trusted_local()
    stream = object()
    with _event_condition:
        lan_streams = sum(not kiosk for kiosk in _event_streams.values())
        if not local and (
            len(_event_streams) >= MAX_SSE_CLIENTS or lan_streams >= MAX_SSE_CLIENTS - 1
        ):
            response = jsonify({"error": "Too many event-stream clients"})
            response.status_code = 503
            response.headers["Retry-After"] = "10"
            return response
        if len(_event_streams) >= MAX_SSE_CLIENTS:
            # A reloaded kiosk page returns before its dead stream is noticed.
            # The reserved slot means the oldest local stream always exists.
            _event_streams.pop(next(token for token, kiosk in _event_streams.items() if kiosk))
            _event_condition.notify_all()
        _event_streams[stream] = local

    def release_slot():
        with _event_condition:
            _event_streams.pop(stream, None)

    try:
        _ensure_event_monitor()
    except Exception:
        release_slot()
        raise

    def generate():
        seen = -1
        deadline = time.monotonic() + SSE_MAX_LIFETIME_SECONDS
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                with _event_condition:
                    if seen == _event_version and stream in _event_streams:
                        _event_condition.wait(timeout=min(15, remaining))
                    if stream not in _event_streams:
                        return  # superseded by a newer kiosk stream
                    signal = dict(_event_signal)
                    version = _event_version
                if version != seen:
                    seen = version
                    yield f"event: playback\ndata: {json.dumps(signal, separators=(',', ':'))}\n\n"
                else:
                    yield ": keepalive\n\n"
        finally:
            release_slot()

    response = Response(generate(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    response.call_on_close(release_slot)
    return response


# ── WLED discovery + setup ───────────────────────────────────


def _wled_known_ips():
    with _wled_devices_lock:
        return list(_wled_devices.keys())


def _wled_record_device(name, ip, port, pixel_count=None, mac=None, preferred=False):
    """Remember a probed WLED device keyed by the address it answered on.

    A configured mDNS name (``mushroom.local``) and the subnet sweep both reach
    the same strip, so without deduplication it appears twice and the kiosk
    offers to "add" the address form of a device that is already configured.
    ``mac`` identifies the hardware; ``preferred`` marks the configured host
    form, which wins over a bare address when both answer.
    """
    if not ip:
        return
    mac = (mac or "").replace(":", "").strip().lower() or None
    with _wled_devices_lock:
        if mac:
            for key, info in list(_wled_devices.items()):
                if key == ip or info.get("mac") != mac:
                    continue
                if info.get("preferred") and not preferred:
                    info["last_seen"] = time.time()
                    return
                _wled_devices.pop(key, None)
        _wled_devices[ip] = {
            "name": name or ip,
            "ip": ip,
            "port": port or 80,
            "pixel_count": pixel_count,
            "mac": mac,
            "preferred": bool(preferred),
            "last_seen": time.time(),
        }


def _wled_active_devices():
    cutoff = time.time() - WLED_DEVICE_TTL_SECONDS
    with _wled_devices_lock:
        # Evict stale entries on read.
        stale = [ip for ip, info in _wled_devices.items() if info["last_seen"] < cutoff]
        for ip in stale:
            _wled_devices.pop(ip, None)
        return [
            {
                "name": info["name"],
                "ip": info["ip"],
                "port": info["port"],
                "pixel_count": info.get("pixel_count"),
            }
            for info in _wled_devices.values()
        ]


WLED_SCAN_INTERVAL_SECONDS = 30
WLED_SCAN_DEMAND_SECONDS = 10
WLED_PROBE_TIMEOUT = 0.4
WLED_PROBE_TOTAL_SECONDS = 1.5
MAX_WLED_INFO_BYTES = 64 * 1024
WLED_PROBE_CONCURRENCY = 32
WLED_SCAN_BATCH_SIZE = 512


def _is_wled_info(info):
    if not isinstance(info, dict):
        return False
    if info.get("brand") == "WLED":
        return True
    # Older firmware does not set "brand"; fall back to a structural check
    # that's unique to WLED: ESP arch + WLED's realtime UDP port + LED config.
    return (
        info.get("arch") in ("esp32", "esp8266")
        and isinstance(info.get("udpport"), int)
        and isinstance(info.get("leds"), dict)
    )


def _probe_wled(host):
    # The timeout applies per read, so an endless stream needs its own limits
    # or one odd device would hold up discovery for good.
    deadline = time.monotonic() + WLED_PROBE_TOTAL_SECONDS
    body = bytearray()
    try:
        with _wled_http.get(
            f"http://{host}/json/info", timeout=WLED_PROBE_TIMEOUT,
            headers={"Connection": "close"}, stream=True, allow_redirects=False,
        ) as resp:
            if resp.status_code != 200:
                return None
            # Larger chunks would wait to fill, past the deadline.
            for byte in resp.iter_content(1):
                body += byte
                if len(body) > MAX_WLED_INFO_BYTES or time.monotonic() > deadline:
                    return None
        info = json.loads(body)
    except (requests.RequestException, ValueError):
        return None
    if not _is_wled_info(info):
        return None
    leds = info.get("leds") or {}
    try:
        pixel_count = int(leds.get("count") or 0) or None
    except (TypeError, ValueError, OverflowError):
        pixel_count = None
    if pixel_count is not None:
        pixel_count = max(1, min(pixel_count, MAX_WLED_PIXELS))
    try:
        parsed = urllib.parse.urlsplit(f"//{host}")
        port = parsed.port or 80
    except ValueError:
        port = 80
    mac = info.get("mac") if isinstance(info.get("mac"), str) else None
    return (info.get("name") or host, host, port, pixel_count, mac)


def _local_scan_network():
    override = os.environ.get("WLED_SCAN_CIDR")
    if override:
        try:
            network = ipaddress.ip_network(override, strict=False)
            return network if isinstance(network, ipaddress.IPv4Network) else None
        except ValueError:
            return None

    local = get_local_ip()
    prefix = 24
    try:
        # Linux exposes the active route's real netmask here. This correctly
        # discovers /22 and similar LANs without adding a platform dependency.
        with open("/proc/net/route", "r") as routes:
            for line in routes.read().splitlines()[1:]:
                fields = line.split()
                if len(fields) >= 8 and fields[1] == "00000000":
                    mask = socket.inet_ntoa(bytes.fromhex(fields[7])[::-1])
                    prefix = ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen
                    break
    except (OSError, ValueError):
        pass
    # Avoid accidentally probing an enterprise /16; /22 still covers the
    # deployed LAN while bounding work to 1,022 hosts.
    prefix = max(prefix, 22)
    try:
        return ipaddress.ip_network(f"{local}/{prefix}", strict=False)
    except ValueError:
        return None


def _request_wled_scan(now=None):
    """Wake the scanner for a short, coalesced discovery-demand window.

    The kiosk calls the discovery endpoint only while its setup UI is useful
    (idle or explicitly open). Keeping demand shorter than the frontend's
    refresh interval means one abandoned request cannot leave a permanent LAN
    sweep behind. Repeated requests extend the window but the scan interval
    and single-flight state still bound work.
    """
    now = time.monotonic() if now is None else now
    with _wled_scan_condition:
        _wled_scan_state["demand_until"] = max(
            _wled_scan_state["demand_until"],
            now + WLED_SCAN_DEMAND_SECONDS,
        )
        _wled_scan_condition.notify_all()


def _claim_wled_scan(now=None):
    """Atomically claim a due scan; exposed separately for deterministic tests."""
    now = time.monotonic() if now is None else now
    with _wled_scan_condition:
        if _wled_scan_state["running"]:
            return False
        if now >= _wled_scan_state["demand_until"]:
            return False
        if now < _wled_scan_state["last_started"] + WLED_SCAN_INTERVAL_SECONDS:
            return False
        _wled_scan_state["running"] = True
        _wled_scan_state["last_started"] = now
        return True


def _finish_wled_scan():
    with _wled_scan_condition:
        _wled_scan_state["running"] = False
        _wled_scan_condition.notify_all()


def _wled_scan_wait_timeout(now):
    """Return None while dormant, otherwise seconds until due/expiry."""
    with _wled_scan_condition:
        demand_remaining = _wled_scan_state["demand_until"] - now
        if demand_remaining <= 0:
            return None
        interval_remaining = (
            _wled_scan_state["last_started"]
            + WLED_SCAN_INTERVAL_SECONDS
            - now
        )
        return max(0.0, min(demand_remaining, interval_remaining))


def _scan_wled_lan_batch(previous_network, scan_cursor):
    """Probe one bounded subnet batch and return updated network/cursor state."""
    local = get_local_ip()
    network = _local_scan_network()
    if network is None:
        return previous_network, scan_cursor
    if network != previous_network:
        print(f"WLED scan: demand-driven discovery on {network}")
        previous_network = network
        scan_cursor = 0

    # Reserve part of the fixed request budget for configured mDNS names so a
    # large subnet never turns the "bounded batch" into 512 plus N requests.
    configured = _wled_config_devices(load_config().get("wled") or {})
    configured_hosts = list(dict.fromkeys(device["host"] for device in configured))[
        :MAX_WLED_DEVICES
    ]
    subnet_batch_size = max(0, WLED_SCAN_BATCH_SIZE - len(configured_hosts))

    all_hosts = [str(h) for h in network.hosts() if str(h) != local]
    if subnet_batch_size == 0:
        targets = []
    elif len(all_hosts) > subnet_batch_size:
        targets = all_hosts[scan_cursor:scan_cursor + subnet_batch_size]
        if len(targets) < subnet_batch_size:
            targets += all_hosts[:subnet_batch_size - len(targets)]
        scan_cursor = (scan_cursor + subnet_batch_size) % len(all_hosts)
    else:
        targets = all_hosts

    # Probe configured mDNS names as well as port 80 across the subnet. Put
    # those first so known strips are refreshed promptly even on a /22 batch.
    targets = list(dict.fromkeys(configured_hosts + targets))
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=WLED_PROBE_CONCURRENCY
    ) as executor:
        configured_set = set(configured_hosts)
        for result in executor.map(_probe_wled, targets):
            if result:
                name, ip, port, pixel_count, *extra = result
                _wled_record_device(
                    name, ip, port, pixel_count,
                    mac=extra[0] if extra else None,
                    preferred=ip in configured_set,
                )
    return previous_network, scan_cursor


def _start_wled_lan_scanner():
    """Start a dormant worker that scans only after recent discovery demand.

    Replaces an earlier mDNS-based browser that bound to UDP 5353 and
    conflicted with avahi-daemon. go-librespot uses avahi for Spotify
    Connect advertisement; the dual-bind triggered a spam of
    "failed handling zeroconf add user request" and intermittent
    receiver dropouts. An HTTP scan touches no shared sockets and
    catches every WLED that's reachable on the LAN.
    """

    with _wled_scan_condition:
        if _wled_scan_state["worker_started"]:
            return False
        _wled_scan_state["worker_started"] = True

    def _run():
        previous_network = None
        scan_cursor = 0
        while True:
            # Keep the scheduling decision and condition wait under the same
            # lock so a request cannot be lost between checking and sleeping.
            with _wled_scan_condition:
                now = time.monotonic()
                if not _claim_wled_scan(now):
                    timeout = _wled_scan_wait_timeout(now)
                    _wled_scan_condition.wait(timeout=timeout)
                    continue
            try:
                previous_network, scan_cursor = _scan_wled_lan_batch(
                    previous_network,
                    scan_cursor,
                )
            except Exception as e:
                print(f"WLED scan error: {e}")
            finally:
                _finish_wled_scan()

    try:
        t = threading.Thread(target=_run, name="wled-lan-scan", daemon=True)
        t.start()
    except Exception:
        with _wled_scan_condition:
            _wled_scan_state["worker_started"] = False
        raise
    return True


@app.route("/api/wled/discovered")
@owner_required
def wled_discovered():
    """Return WLED devices currently visible on the LAN.

    ``?routine=1`` marks a background check rather than someone looking for
    lights; it does not sweep the network once lights are set up.
    """
    routine = request.args.get("routine") == "1"
    if not routine or not _wled_config_devices(load_config().get("wled") or {}):
        _request_wled_scan()
    return jsonify({"devices": _wled_active_devices()})


def _wled_config_devices(wled):
    """Same shape as wled_sync._normalize_devices — kept here to avoid a
    cross-module import. Returns a list of {host, name, pixel_count}."""
    raw = wled.get("devices")
    out = []
    if isinstance(raw, list) and raw:
        for entry in raw[:MAX_WLED_DEVICES]:
            if not isinstance(entry, dict):
                continue
            try:
                out.append(_validate_wled_device(entry))
            except ValueError:
                continue
        return out
    legacy_host = (wled.get("host") or "").strip()
    if legacy_host:
        try:
            out.append(_validate_wled_device({
                "host": legacy_host,
                "name": wled.get("name") or legacy_host,
                "pixel_count": wled.get("pixel_count") or 46,
            }))
        except ValueError:
            pass
    return out


MAX_WLED_DEVICES = 16
MAX_WLED_PIXELS = 2048
MAX_WLED_NAME_LENGTH = 64
MAX_WLED_HOST_LENGTH = 253


def _bounded_float(value, default, minimum, maximum, field):
    try:
        result = float(default if value is None else value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be numeric")
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return result


def _validate_wled_host(value):
    if not isinstance(value, str):
        raise ValueError("host must be a string")
    host = value.strip()
    if not host or len(host) > MAX_WLED_HOST_LENGTH or any(c.isspace() for c in host):
        raise ValueError("host is missing or too long")
    # wled_sync sends UDP to this value, so an HTTP URL or :port suffix is not
    # meaningful here. Discovery keeps its HTTP port as separate metadata.
    if not re.fullmatch(r"[A-Za-z0-9._-]+", host):
        raise ValueError("host must be a bare LAN IPv4 address or DNS/mDNS name")
    hostname = host
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if hostname.startswith((".", "-")) or hostname.endswith((".", "-")) or ".." in hostname:
            raise ValueError("host is not a valid hostname")
    else:
        if not (address.is_private or address.is_link_local or address.is_loopback):
            raise ValueError("WLED IP must be on the local network")
    return host


def _validate_wled_device(entry):
    if not isinstance(entry, dict):
        raise ValueError("each device must be an object")
    host = _validate_wled_host(entry.get("host"))
    name_value = entry.get("name") or host
    if not isinstance(name_value, str):
        raise ValueError("name must be a string")
    name = name_value.strip()
    if not name or len(name) > MAX_WLED_NAME_LENGTH:
        raise ValueError(f"name must be 1-{MAX_WLED_NAME_LENGTH} characters")
    pixels = entry.get("pixel_count", 46)
    if isinstance(pixels, bool):
        raise ValueError("pixel_count must be an integer")
    try:
        pixels = int(pixels)
    except (TypeError, ValueError):
        raise ValueError("pixel_count must be an integer")
    if not 1 <= pixels <= MAX_WLED_PIXELS:
        raise ValueError(f"pixel_count must be between 1 and {MAX_WLED_PIXELS}")
    reverse = entry.get("reverse", False)
    if not isinstance(reverse, bool):
        raise ValueError("reverse must be true or false")
    return {
        "host": host,
        "name": name,
        "pixel_count": pixels,
        "reverse": reverse,
        "phase_offset": _bounded_float(entry.get("phase_offset"), 0, -1, 1, "phase_offset"),
        "brightness": _bounded_float(entry.get("brightness"), 1, 0.05, 1, "brightness"),
        "gamma": _bounded_float(entry.get("gamma"), 1, 0.5, 3, "gamma"),
    }


def _lighting_revision(wled):
    """Revision of the editable list and switch, independent of OAuth changes."""
    payload = [bool(wled.get("enabled")), _wled_config_devices(wled)]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class _LightingConflict(Exception):
    pass


@app.route("/api/wled/status")
@owner_required
def wled_status():
    """Return the kiosk-facing WLED configuration state."""
    config = load_config()
    wled = config.get("wled") or {}
    devices = _wled_config_devices(wled)
    return jsonify({
        "enabled": bool(devices and wled.get("enabled")),
        "devices": devices,
        "configured": bool(devices),
        "revision": _lighting_revision(wled),
        "hue_follow": _read_wled_runtime_status().get("hue_follow", {
            "enabled": False, "host": "", "active": False,
        }),
    })


@app.route("/api/wled/devices", methods=["POST"])
@owner_required
def wled_devices_update():
    """Atomically replace the configured WLED device list.

    Body: {"devices": [{"host": "...", "name": "...", "pixel_count": 46}], "enabled": bool}
    Sending {"devices": []} clears the list (and effectively releases WLED on
    the next wled_sync tick). A revision from GET status protects drafts
    against another editor. Legacy clients without a revision still get 204.
    """
    data = _request_json_object()
    if data is None:
        return jsonify({"error": "JSON object required"}), 400
    incoming = data.get("devices")
    if not isinstance(incoming, list):
        return jsonify({"error": "devices must be a list"}), 400

    if len(incoming) > MAX_WLED_DEVICES:
        return jsonify({"error": f"at most {MAX_WLED_DEVICES} devices are supported"}), 400
    try:
        devices = [_validate_wled_device(entry) for entry in incoming]
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if "enabled" in data and not isinstance(data["enabled"], bool):
        return jsonify({"error": "enabled must be true or false"}), 400
    if len({d["host"].lower() for d in devices}) != len(devices):
        return jsonify({"error": "Each light needs its own IP address or hostname."}), 400
    if "revision" in data and not isinstance(data["revision"], str):
        return jsonify({"error": "Missing lighting revision. Reload the saved lights."}), 400

    def store(latest):
        wled = latest.get("wled") if isinstance(latest.get("wled"), dict) else {}
        if "revision" in data and data["revision"] != _lighting_revision(wled):
            raise _LightingConflict
        wled["devices"] = devices
        for legacy_key in ("host", "name", "pixel_count"):
            wled.pop(legacy_key, None)
        wled["enabled"] = bool(devices) and data.get("enabled", True)
        latest["wled"] = wled
        return _lighting_revision(wled)

    try:
        revision = update_config(store)
    except _LightingConflict:
        return jsonify({
            "code": "lighting_changed",
            "error": "Lights changed on another screen. Review the saved lights before trying again.",
        }), 409
    if "revision" in data:
        return jsonify({"revision": revision})
    return "", 204


def _cpu_temperature_c():
    for path in ("/sys/class/thermal/thermal_zone0/temp", "/sys/class/hwmon/hwmon0/temp1_input"):
        try:
            with open(path, "r") as f:
                return round(float(f.read().strip()) / 1000, 1)
        except (OSError, ValueError):
            continue
    return None


def _read_wled_runtime_status():
    """Read the service-owned status file with strict size/schema/type bounds."""
    def safe_int(value, maximum=1_000_000_000):
        try:
            return max(0, min(int(value or 0), maximum))
        except (TypeError, ValueError, OverflowError):
            return 0

    def safe_number(value):
        try:
            value = float(value)
            return value if math.isfinite(value) and 0 <= value <= 86400 else None
        except (TypeError, ValueError, OverflowError):
            return None

    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(WLED_STATUS_FILE, flags)
        try:
            file_stat = os.fstat(fd)
            if (
                not stat.S_ISREG(file_stat.st_mode)
                or file_stat.st_size <= 0
                or file_stat.st_size > MAX_RUNTIME_STATE_BYTES
            ):
                return {"ok": False, "reason": "invalid_size"}
            with os.fdopen(fd, "rb") as status_file:
                fd = None
                raw = status_file.read(MAX_RUNTIME_STATE_BYTES + 1)
        finally:
            if fd is not None:
                os.close(fd)
        if len(raw) > MAX_RUNTIME_STATE_BYTES:
            return {"ok": False, "reason": "invalid_size"}
        data = json.loads(raw)
    except FileNotFoundError:
        return {"ok": False, "reason": "status_file_missing"}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"ok": False, "reason": "status_file_invalid"}
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        return {"ok": False, "reason": "unsupported_schema"}
    try:
        updated = float(data.get("updated_unix"))
    except (TypeError, ValueError):
        return {"ok": False, "reason": "missing_timestamp"}
    age = time.time() - updated
    if not math.isfinite(age) or age < -60:
        return {"ok": False, "reason": "future_timestamp"}

    playback = data.get("playback") if isinstance(data.get("playback"), dict) else {}
    safe_playback = {
        "state": str(playback.get("state") or "unknown")[:32],
        "thread_alive": bool(playback.get("thread_alive", False)),
        "consecutive_failures": safe_int(playback.get("consecutive_failures"), 1_000_000),
        "last_error": str(playback.get("last_error") or "")[:256] or None,
        "last_poll_age_seconds": safe_number(playback.get("last_poll_age_seconds")),
        "last_success_age_seconds": safe_number(playback.get("last_success_age_seconds")),
        "failure_grace_seconds": safe_number(playback.get("failure_grace_seconds")),
    }
    hosts = data.get("hosts_seen") if isinstance(data.get("hosts_seen"), list) else []
    stale = age > 30
    # Only the lighting process knows its environment-supplied Hue mapping.
    # Retain that attribution while stale, but never claim live output.
    hue = data.get("hue_follow")
    hue_host = ""
    if isinstance(hue, dict):
        try:
            hue_host = _validate_wled_host(hue.get("device"))
        except ValueError:
            pass
    return {
        "ok": not stale,
        "stale": stale,
        "reason": "stale" if stale else None,
        "age_seconds": round(max(0, age), 1),
        "enabled": bool(data.get("enabled", False)),
        "configured_devices": safe_int(data.get("configured_devices"), MAX_WLED_DEVICES),
        "rendering": bool(data.get("rendering", False)),
        "spin_speed": safe_number(data.get("spin_speed")),
        "udp_datagrams_queued": safe_int(data.get("udp_datagrams_queued")),
        "udp_local_send_errors": safe_int(data.get("udp_local_send_errors")),
        "hosts_seen": [str(host)[:MAX_WLED_HOST_LENGTH] for host in hosts[:MAX_WLED_DEVICES]],
        "hue_follow": {
            "enabled": bool(hue_host),
            "host": hue_host,
            "light_id": safe_int(hue.get("light_id"), 65535) if hue_host else 0,
            "stale": stale,
            "active": bool(hue_host and not stale and hue.get("active") is True),
        },
        "playback": safe_playback,
    }


@app.route("/api/diagnostics")
@owner_required
def diagnostics():
    """Bounded component health for the hidden owner diagnostics panel."""
    go_available, go_state = read_go_librespot_state()
    disk = shutil.disk_usage(BASE_DIR)
    try:
        load_average = [round(value, 2) for value in os.getloadavg()]
    except (AttributeError, OSError):
        load_average = None
    config = _prune_expired_profiles()
    wled = config.get("wled") or {}
    profile_context = _receiver_context(config)
    active_crate_cache = _crate_cache_for(profile_context["cache_key"])
    caches = {
        "tracks": len(_track_cache),
        "albums": len(_album_cache),
        "album_tracks": len(_album_tracks_cache),
        "artists": len(_artist_albums_cache),
        "artwork": len(_uri_image_cache),
        "lyrics": len(_lyrics_cache),
    }
    return jsonify({
        "uptime_seconds": round(time.time() - _started_at, 1),
        "server": {"port": SERVER_PORT, "pid": os.getpid()},
        "config": config_status(),
        "receiver": {"available": go_available, "active": go_state is not None},
        "events": {"version": _event_version, "clients": len(_event_streams), "max_clients": MAX_SSE_CLIENTS},
        "crate": {
            "building": _crate_building,
            "account_generation": _account_generation,
            "profile_state": profile_context["profile_state"],
            "profile_epoch": profile_context["profile_epoch"],
            "cache_count": len(_crate_caches),
            "age_seconds": round(max(0, time.time() - active_crate_cache["built_at"]), 1)
            if active_crate_cache["built_at"] else None,
        },
        "wled": {
            "enabled": bool(wled.get("enabled", False)),
            "configured_devices": len(_wled_config_devices(wled)),
            "discovered_devices": len(_wled_active_devices()),
            "runtime": _read_wled_runtime_status(),
        },
        "lyrics": {
            "circuit_open": time.time() < _lyrics_breaker_until,
            "retry_after": max(0, round(_lyrics_breaker_until - time.time(), 1)),
        },
        "system": {
            "cpu_temperature_c": _cpu_temperature_c(),
            "load_average": load_average,
            "disk_free_bytes": disk.free,
            "disk_total_bytes": disk.total,
        },
        "caches": caches,
    })


def _lyrics_retry(status, seconds):
    """Not an answer about the song: the page should ask again."""
    response = jsonify({"syncedLyrics": "", "plainLyrics": "", "status": status, "retry_after": seconds})
    response.status_code = 503
    response.headers["Retry-After"] = str(seconds)
    return response


def _search_lyrics(track_name, artist_names, duration):
    """Looser LRCLIB lookup for editions its exact match does not list.

    Only the same title and artist at nearly the same length is accepted;
    another version's timings would scroll out of step.
    """
    if not duration:
        return None
    resp = _http.get("https://lrclib.net/api/search", params={
        "track_name": track_name, "artist_name": artist_names[0],
    }, headers={"User-Agent": "SpotifyPiDisplay/2.0"}, timeout=3.5)
    if resp.status_code != 200:
        raise requests.RequestException(f"LRCLIB search returned {resp.status_code}")
    results = resp.json()
    for entry in results if isinstance(results, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("syncedLyrics"), str):
            continue
        length = entry.get("duration")
        if (
            entry["syncedLyrics"]
            and isinstance(length, (int, float)) and abs(length - duration) <= 2
            and str(entry.get("trackName") or "").strip().casefold() == track_name.casefold()
            and artist_names[0].casefold() in str(entry.get("artistName") or "").casefold()
        ):
            return entry
    return None


@app.route("/api/lyrics")
def lyrics():
    """Fetch/cache LRCLIB lyrics, scoped to the record currently displayed."""
    track_name = request.args.get("track", "").strip()
    artist_name = request.args.get("artist", "").strip()
    album_name = request.args.get("album", "").strip()
    duration_raw = request.args.get("duration", "0")
    if not track_name or not artist_name:
        return jsonify({"error": "Missing track/artist"}), 400
    if any(len(value) > 200 for value in (track_name, artist_name, album_name)):
        return jsonify({"error": "Lyrics query is too long"}), 400
    try:
        duration = max(0, min(24 * 60 * 60, int(float(duration_raw or 0))))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid duration"}), 400

    state = read_playback_state()
    item = (state or {}).get("item") or {}
    current_track = str(item.get("name") or "").strip()
    current_artists = [str(a.get("name") or "").strip() for a in (item.get("artists") or [])]
    current_album = str((item.get("album") or {}).get("name") or "").strip()
    normalized_artists = {name.casefold() for name in current_artists if name}
    if current_artists:
        normalized_artists.add(", ".join(current_artists).casefold())
    if (
        not (item.get("id") or item.get("uri"))
        or track_name.casefold() != current_track.casefold()
        or artist_name.casefold() not in normalized_artists
        or (album_name and current_album and album_name.casefold() != current_album.casefold())
    ):
        return jsonify({"error": "Lyrics are only available for the current track"}), 409

    cache_key = str(item.get("id") or item.get("uri"))
    cached = _lyrics_cache.get(cache_key)
    if cached is not None:
        return jsonify({**cached, "cached": True})

    global _lyrics_breaker_until
    with _lyrics_lock:
        if time.time() < _lyrics_breaker_until:
            return _lyrics_retry(
                "temporarily_unavailable", max(1, int(_lyrics_breaker_until - time.time()))
            )
        if cache_key in _lyrics_inflight:
            return _lyrics_retry("pending", 1)
        _lyrics_inflight.add(cache_key)
    try:
        try:
            resp = _http.get("https://lrclib.net/api/get", params={
                "track_name": track_name,
                "artist_name": artist_name,
                "album_name": album_name,
                "duration": duration,
            }, headers={"User-Agent": "SpotifyPiDisplay/2.0"}, timeout=3.5)
            found = None
            if resp.status_code == 404:
                found = _search_lyrics(track_name, [a for a in current_artists if a] or [artist_name], duration)
            if resp.status_code == 200 or found:
                data = found or resp.json()
                if not isinstance(data, dict):
                    raise ValueError("LRCLIB returned invalid JSON")
                payload = {
                    "syncedLyrics": data.get("syncedLyrics") or "",
                    "plainLyrics": data.get("plainLyrics") or "",
                    "status": "ok",
                }
                _lyrics_cache.set(cache_key, payload, ttl=24 * 60 * 60)
                return jsonify({**payload, "cached": False})
            if resp.status_code in (404, 400):
                payload = {"syncedLyrics": "", "plainLyrics": "", "status": "not_found"}
                _lyrics_cache.set(cache_key, payload, ttl=6 * 60 * 60)
                return jsonify({**payload, "cached": False})
            raise requests.RequestException(f"LRCLIB returned {resp.status_code}")
        except (requests.RequestException, ValueError) as e:
            print(f"Lyrics lookup failed: {e}")
            now = time.time()
            with _lyrics_lock:
                while _lyrics_failure_times and _lyrics_failure_times[0] < now - 60:
                    _lyrics_failure_times.popleft()
                _lyrics_failure_times.append(now)
                if len(_lyrics_failure_times) >= 3:
                    _lyrics_breaker_until = now + 60
            return _lyrics_retry("upstream_error", 10)
    finally:
        with _lyrics_lock:
            _lyrics_inflight.discard(cache_key)


# ── Idle weather backdrop ────────────────────────────────────

WEATHER_DEFAULT = {"name": "Selby", "latitude": 53.7837, "longitude": -1.0672}
WEATHER_REFRESH_SECONDS = 30 * 60
WEATHER_RETRY_SECONDS = 5 * 60
WEATHER_STALE_SECONDS = 6 * 60 * 60
WEATHER_FIELDS = {
    # payload key: Open-Meteo hourly variable
    "code": "weather_code",
    "temp": "temperature_2m",
    "wind": "wind_speed_10m",
    "gust": "wind_gusts_10m",
    "direction": "wind_direction_10m",
    "rain": "precipitation",
    "chance": "precipitation_probability",
    "cloud": "cloud_cover",
    "visibility": "visibility",
}


def _weather_hours(data, now):
    """Return the next 24 forecast hours as plain measured values.

    The display shapes its shader from these numbers (wind drives motion and
    turbulence, rain rate drives darkness and density, cloud drives cover), so
    the server only validates, trims and marks the hours holding sunrise or
    sunset.
    """
    hourly = data.get("hourly") or {}
    daily = data.get("daily") or {}
    times = hourly.get("time") or []
    columns = {key: hourly.get(name) or [] for key, name in WEATHER_FIELDS.items()}
    columns["day"] = hourly.get("is_day") or []
    if not times or any(len(values) != len(times) for key, values in columns.items() if key not in ("visibility", "direction")):
        raise ValueError("Open-Meteo returned incomplete hourly data")
    turns = [(t, "dawn") for t in daily.get("sunrise") or []]
    turns += [(t, "dusk") for t in daily.get("sunset") or []]

    def number(key, index, default=0.0):
        values = columns[key]
        value = values[index] if index < len(values) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return default
        return float(value)

    hours = []
    for index, start in enumerate(times):
        if start + 3600 <= now:
            continue
        if len(hours) == 24:
            break
        if number("code", index, None) is None or number("temp", index, None) is None:
            continue
        visibility = number("visibility", index, None)
        direction = number("direction", index, None)
        hours.append({
            "from": int(start),
            "code": int(number("code", index)),
            "day": bool(number("day", index)),
            "temp": round(number("temp", index), 1),
            "wind": round(max(0.0, number("wind", index)), 1),
            "gust": round(max(0.0, number("gust", index)), 1),
            "direction": None if direction is None else round(direction) % 360,
            "rain": round(max(0.0, number("rain", index)), 2),
            "chance": round(min(100.0, max(0.0, number("chance", index)))),
            "cloud": round(min(100.0, max(0.0, number("cloud", index)))),
            "visibility": None if visibility is None else round(max(0.0, visibility)),
            "golden": next((name for turn, name in turns if start <= turn < start + 3600), None),
        })
    if not hours:
        raise ValueError("Open-Meteo returned no future hours")
    return hours


def _weather_settings(config=None):
    config = load_config() if config is None else config
    settings = dict(config.get("weather") or {})
    # Name and coordinates describe one place: never mix them with the default.
    if not isinstance(settings.get("latitude"), (int, float)) or not isinstance(settings.get("longitude"), (int, float)):
        settings.update(WEATHER_DEFAULT)
    return settings


@app.route("/api/weather/backdrop")
def weather_backdrop():
    """Return the next 24 forecast hours that shape the idle backdrop.

    The forecast is fetched at most every half hour, failures back off for five
    minutes, and the last good forecast keeps serving for six hours so a quiet
    network never blanks the idle screen. Only the configured coordinates are
    sent to Open-Meteo; no listening data leaves the display.
    """
    settings = _weather_settings()
    if settings.get("enabled") is False:
        return jsonify(error="Weather backdrops are disabled"), 404
    key = (round(float(settings["latitude"]), 4), round(float(settings["longitude"]), 4))
    now = time.time()
    with _weather_lock:
        state = _weather_state
        if state["key"] != key:
            state.update(key=key, fetched_at=0.0, failed_at=0.0, payload=None)
        fresh = state["payload"] and now - state["fetched_at"] < WEATHER_REFRESH_SECONDS
        backing_off = now - state["failed_at"] < WEATHER_RETRY_SECONDS
        fetch = not fresh and not backing_off and not state["fetching"]
        if fetch:
            state["fetching"] = True
    if fetch:
        try:
            resp = _http.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": key[0],
                "longitude": key[1],
                "hourly": "is_day," + ",".join(WEATHER_FIELDS.values()),
                "daily": "sunrise,sunset",
                "forecast_days": 2,
                "timezone": "auto",
                "timeformat": "unixtime",
            }, headers={"User-Agent": "SpotifyPiDisplay/2.0"}, timeout=4)
            if resp.status_code != 200:
                raise requests.RequestException(f"Open-Meteo returned {resp.status_code}")
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("Open-Meteo returned invalid JSON")
            payload = {"location": settings.get("name") or "",
                       "fetched_at": int(now), "hours": _weather_hours(data, now)}
            with _weather_lock:
                if state["key"] == key:
                    state.update(payload=payload, fetched_at=now, failed_at=0.0)
        except (requests.RequestException, ValueError, TypeError) as e:
            print(f"Weather lookup failed: {e}")
            with _weather_lock:
                state["failed_at"] = now
        finally:
            with _weather_lock:
                state["fetching"] = False
    with _weather_lock:
        payload = state["payload"] if state["key"] == key else None
        fetched_at = state["fetched_at"]
    if not payload or now - fetched_at > WEATHER_STALE_SECONDS:
        return jsonify(error="Forecast is temporarily unavailable"), 503
    # Drop hours that have finished since the cached fetch.
    hours = [hour for hour in payload["hours"] if hour["from"] + 3600 > now]
    if not hours:
        return jsonify(error="Forecast is temporarily unavailable"), 503
    return jsonify({**payload, "hours": hours, "stale": now - fetched_at >= WEATHER_REFRESH_SECONDS})


def _start_background_services():
    global _background_started
    with _background_lock:
        if _background_started:
            return
        components = (
            ("backlight", lambda: _get_backlight_controller().start()),
            ("wled_scanner", _start_wled_lan_scanner),
            ("crate", _rebuild_crate_async),
            ("events", _ensure_event_monitor),
        )
        for name, starter in components:
            if name in _background_components_started:
                continue
            try:
                starter()
            except Exception as error:
                # Keep unrelated components alive and retry only the failed
                # starter on the next request.
                print(f"Background component {name} failed to start: {error}")
                continue
            _background_components_started.add(name)
        _background_started = len(_background_components_started) == len(components)


_vinyl_covers = CoverRefresh(sys.modules[__name__])
register_collection_routes(app, sys.modules[__name__])
longplay.register(app, sys.modules[__name__])


if __name__ == "__main__":
    _start_background_services()
    # Production listens on the LAN through the hardened waitress service.
    # The development server is loopback-only unless explicitly overridden.
    app.run(host=os.environ.get("BIND_HOST", "127.0.0.1"), port=SERVER_PORT, debug=False)
