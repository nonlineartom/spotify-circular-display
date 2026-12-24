import json
import os
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import server


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def client(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "client_id": "client-id",
        "client_secret": "client-secret",
        "public_base_url": "http://localhost",
        "security": {"owner_token": "owner-secret", "session_secret": "test-session"},
    }))
    monkeypatch.setattr(server, "CONFIG_FILE", str(config_path))
    monkeypatch.setattr(server, "RECENT_SPINS_FILE", str(tmp_path / "recent.json"))
    server.app.config.update(TESTING=True, SECRET_KEY="test-session", MAX_CONTENT_LENGTH=64 * 1024)
    server._rate_buckets.clear()
    server._pairing_tokens.clear()
    server._pairing_receipts.clear()
    server._kiosk_pairing.update({
        "url": None,
        "digest": None,
        "expires_at": 0,
        "profile_epoch": None,
        "profile_kind": None,
    })
    server._legacy_migration_attempts.clear()
    server._profile_prune_next = 0.0
    server._lyrics_cache.clear()
    server._lyrics_failure_times.clear()
    server._lyrics_inflight.clear()
    server._lyrics_breaker_until = 0
    server._weather_state.update(key=None, fetched_at=0.0, failed_at=0.0, fetching=False, payload=None)
    server._track_cache.clear()
    server._album_cache.clear()
    server._album_tracks_cache.clear()
    server._artist_albums_cache.clear()
    server._uri_image_cache.clear()
    server._uri_image_failed.clear()
    server._enrich_last_attempt.clear()
    server._playlist_cache = {"loaded_at": 0, "items": []}
    server._recent_spins = {"loaded": False, "accounts": {}}
    server._recent_spins_dirty = False
    server._last_spin_key = None
    server._receiver_failing_since = None
    server._last_household_account_id = None
    server._crate_cache.update({"built_at": 0, "payload": None})
    server._crate_caches.clear()
    server._crate_caches["generic"] = server._crate_cache
    server._crate_building = False
    server._crate_building_key = None
    server._account_generation = 0
    server._profile_generations.clear()
    server._event_streams.clear()
    server._background_started = False
    server._background_components_started.clear()
    with server._wled_devices_lock:
        server._wled_devices.clear()
    with server._wled_scan_condition:
        server._wled_scan_state.update({
            "demand_until": 0.0,
            "last_started": float("-inf"),
            "running": False,
            "worker_started": False,
        })
    server._backlight_controller = None
    server._user_token = None
    server._user_token_expiry = 0
    server._user_token_grant_id = None
    server._user_tokens.clear()
    server._client_token = None
    server._client_token_expiry = 0
    server._client_token_retry_at = 0.0
    server._spotify_blocked.clear()

    send = server._http.send

    def no_network(request, **kwargs):
        if urlsplit(request.url).hostname == "127.0.0.1":
            return send(request, **kwargs)
        raise server.requests.ConnectionError(f"unstubbed request to {request.url}")

    monkeypatch.setattr(server._http, "send", no_network)
    with server._receiver_identity_lock:
        server._receiver_identity.update({
            "alias": None,
            "epoch": "test-receiver-epoch",
            "active": False,
        })
    yield server.app.test_client(), config_path


def remote(address="192.168.24.40"):
    return {"REMOTE_ADDR": address}


def phone_get(web, path):
    return web.get(
        path,
        base_url="https://display.example",
        environ_base=remote(),
    )


def enable_phone_pairing(config_path):
    config = json.loads(config_path.read_text())
    config["public_base_url"] = "https://display.example"
    config["redirect_uri"] = "https://display.example/callback"
    config_path.write_text(json.dumps(config))


def receiver_status(username="receiver-user"):
    return {
        "username": username,
        "paused": False,
        "buffering": False,
        "volume": 25,
        "volume_steps": 100,
        "track": {
            "uri": "spotify:track:active",
            "name": "Active",
            "artist_names": ["Artist"],
            "album_name": "Album",
            "duration": 180000,
            "position": 1000,
        },
    }


def spotify_get_for_identity(username="receiver-user", account_id="account-stable"):
    def get(url, **_kwargs):
        if url.endswith("/status"):
            return FakeResponse(payload=receiver_status(username))
        if url.endswith("/me"):
            return FakeResponse(payload={
                "id": username,
                "account_id": account_id,
                "display_name": "Listener",
            })
        raise AssertionError(f"unexpected GET {url}")
    return get


def store_profile(config_path, account_id="account-stable", alias="receiver-user", token="refresh"):
    config = json.loads(config_path.read_text())
    profiles = config.setdefault("spotify_profiles", {}).setdefault("profiles", {})
    authorized_at = time.time()
    profiles[account_id] = {
        "account_id": account_id,
        "display_name": account_id,
        "refresh_token": token,
        "kind": "household",
        "connected_at": authorized_at,
        "expires_at": None,
        "authorized_at": authorized_at,
        "reauthorize_at": server.reauthorization_deadline(authorized_at),
        "scopes": ["user-library-read", "user-top-read"],
        "receiver_aliases": [alias],
    }
    config_path.write_text(json.dumps(config))


def mark_profile_reauth_due(config_path, account_id="account-stable"):
    config = json.loads(config_path.read_text())
    profile = config["spotify_profiles"]["profiles"][account_id]
    profile["authorized_at"] = time.time() - 200 * 24 * 60 * 60
    profile["reauthorize_at"] = time.time() - 1
    config_path.write_text(json.dumps(config))


def test_idle_playlist_loader_skips_wrong_json_shapes(client, tmp_path, monkeypatch):
    _web, _ = client
    source = tmp_path / "idle.json"
    monkeypatch.setattr(server, "IDLE_PLAYLISTS_FILE", str(source))

    source.write_text(json.dumps(["wrong-root"]))
    assert server.load_idle_playlists() == []

    server._playlist_cache = {"loaded_at": 0, "items": []}
    source.write_text(json.dumps({
        "playlists": [
            None,
            "wrong-entry",
            {"uri": 42},
            {
                "uri": "spotify:playlist:safe",
                "title": ["wrong-title"],
                "subtitle": None,
                "image": "/static/safe.svg",
                "accent": 123,
            },
        ],
    }))
    assert server.load_idle_playlists() == [{
        "id": "house-3",
        "title": "Playlist",
        "subtitle": "House pick",
        "uri": "spotify:playlist:safe",
        "image": "/static/safe.svg",
        "accent": "#ffffff",
    }]


def test_recent_spin_loader_skips_wrong_json_shapes(client, tmp_path, monkeypatch):
    _web, _ = client
    source = tmp_path / "recent.json"
    monkeypatch.setattr(server, "RECENT_SPINS_FILE", str(source))

    source.write_text(json.dumps(["wrong-root"]))
    server._load_recent_spins()
    assert server._recent_spins == {"loaded": True, "accounts": {}}

    # A pre-profile list has no owner, so it must not be shown to anyone.
    server._recent_spins = {"loaded": False, "accounts": {}}
    source.write_text(json.dumps({"items": [{"uri": "spotify:album:unattributed"}]}))
    server._load_recent_spins()
    assert server._recent_spins["accounts"] == {}

    server._recent_spins = {"loaded": False, "accounts": {}}
    source.write_text(json.dumps({"accounts": {"broken": "x", "account-a": [
        None,
        "wrong-entry",
        {"uri": 42},
        {"uri": "spotify:album:safe", "artist_ids": ["artist", None, 7]},
    ]}}))
    server._load_recent_spins()
    assert server._recent_spins["accounts"] == {"account-a": [{
        "uri": "spotify:album:safe",
        "artist_ids": ["artist"],
    }]}


def test_legacy_runtime_state_rejects_symlinks_and_oversized_files(client, tmp_path, monkeypatch):
    _web, _ = client
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"is_playing": True}))
    state_file = tmp_path / "spotify-state.json"
    state_file.symlink_to(target)
    monkeypatch.setattr(server, "STATE_FILE", str(state_file))
    monkeypatch.setattr(server, "LEGACY_STATE_FILE", str(state_file))

    assert server._read_legacy_state_file()[0] is None

    state_file.unlink()
    state_file.write_bytes(b"x" * (server.MAX_RUNTIME_STATE_BYTES + 1))
    assert server._read_legacy_state_file()[0] is None


def test_wled_runtime_status_rejects_symlinks(client, tmp_path, monkeypatch):
    _web, _ = client
    target = tmp_path / "target.json"
    target.write_text(json.dumps({"schema_version": 1, "updated_unix": time.time()}))
    status_file = tmp_path / "wled-status.json"
    status_file.symlink_to(target)
    monkeypatch.setattr(server, "WLED_STATUS_FILE", str(status_file))

    assert server._read_wled_runtime_status() == {
        "ok": False,
        "reason": "status_file_invalid",
    }


def test_oauth_error_is_json_not_reflected_html(client):
    web, _ = client
    response = web.get("/callback?error=%3Cscript%3Ealert(1)%3C/script%3E")
    assert response.status_code == 400
    assert response.is_json
    assert b"<script>" not in response.data


@pytest.mark.parametrize("path", [
    "/api/auth/owner",
    "/api/control/seek",
    "/api/control/volume",
    "/api/backlight",
    "/api/idle/play",
    "/api/album/play-track",
    "/api/wled/devices",
])
def test_mutation_routes_reject_wrong_shaped_json_roots(client, path):
    web, _ = client
    response = web.post(path, json=["not", "an", "object"])
    assert response.status_code == 400
    assert response.get_json()["error"] == "JSON object required"


@pytest.mark.parametrize("path,body", [
    ("/api/control/seek", {"position_ms": True}),
    ("/api/control/volume", {"percent": False}),
    ("/api/idle/play", {"uri": []}),
    ("/api/album/play-track", {"uri": 42}),
])
def test_mutation_routes_reject_wrong_scalar_types(client, path, body):
    web, _ = client
    assert web.post(path, json=body).status_code == 400


def test_oauth_uses_state_and_pkce_and_stores_persistent_household_profile(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post("/api/auth/pairing").get_json()
    assert pairing["profile_kind"] == "household"
    parsed_pairing = urlsplit(pairing["join_url"])
    assert phone_get(web, parsed_pairing.path).status_code == 302
    login = phone_get(web, "/login")
    assert login.status_code == 302
    query = parse_qs(urlsplit(login.location).query)
    assert query["state"][0]
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["code_challenge"][0]) >= 43

    captured = {}

    def token_exchange(_url, **kwargs):
        captured.update(kwargs)
        return FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": 60,
            "scope": "playlist-read-private user-library-read user-top-read",
        })

    monkeypatch.setattr(server._http, "post", token_exchange)
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())
    callback = phone_get(web, f"/callback?code=abc&state={query['state'][0]}")
    assert callback.location == "/connect?auth=ok"
    assert captured["data"]["code_verifier"]
    saved = json.loads(config_path.read_text())
    profile = saved["spotify_profiles"]["profiles"]["account-stable"]
    assert profile["refresh_token"] == "refresh"
    assert profile["kind"] == "household"
    assert profile["expires_at"] is None
    assert profile["authorized_at"] > 0
    assert profile["reauthorize_at"] == server.reauthorization_deadline(
        profile["authorized_at"]
    )
    assert profile["receiver_aliases"] == ["receiver-user"]


def test_oauth_rejects_wrong_state_without_token_exchange(client, monkeypatch):
    web, _ = client
    web.get("/login")
    monkeypatch.setattr(server._http, "post", lambda *_a, **_k: pytest.fail("must not exchange"))
    response = web.get("/callback?code=abc&state=wrong")
    assert response.status_code == 400


@pytest.mark.parametrize("payload", [
    ["wrong-shape"],
    {"access_token": [], "refresh_token": {}},
    {"access_token": "access", "refresh_token": 42},
])
def test_oauth_malformed_token_payload_degrades_to_502(client, monkeypatch, payload):
    web, _ = client
    login = web.get("/login")
    query = parse_qs(urlsplit(login.location).query)
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload=payload),
    )

    response = web.get(f"/callback?code=abc&state={query['state'][0]}")

    assert response.status_code == 502
    assert "token response" in response.get_json()["error"]


def test_oauth_invalid_expiry_uses_bounded_default(client, monkeypatch):
    web, _ = client
    login = web.get("/login")
    query = parse_qs(urlsplit(login.location).query)
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": "not-a-number",
        }),
    )
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())
    before = time.time()

    response = web.get(f"/callback?code=abc&state={query['state'][0]}")

    assert response.status_code == 302
    assert before + 3500 < server._user_token_expiry < before + 3700


def test_pairing_link_is_one_use_and_only_allows_oauth_start(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post("/api/auth/pairing")
    assert pairing.status_code == 200
    path = urlsplit(pairing.get_json()["join_url"]).path + "?" + urlsplit(pairing.get_json()["join_url"]).query

    consumed = phone_get(web, path)
    assert consumed.status_code == 302
    assert consumed.location == "/join"
    login = phone_get(web, "/login?playlist=1")
    assert login.status_code == 302
    assert web.get("/api/wled/status", environ_base=remote()).status_code == 401
    assert phone_get(web, path).status_code == 400


def test_pairing_defaults_to_household_even_without_playlist_query(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post("/api/auth/pairing").get_json()
    parsed = urlsplit(pairing["join_url"])
    path = parsed.path + "?" + parsed.query
    assert phone_get(web, path).status_code == 302

    login = phone_get(web, "/login")
    query = parse_qs(urlsplit(login.location).query)
    assert "user-library-read" in query["scope"][0]
    assert "playlist-read-private" in query["scope"][0]
    with web.session_transaction(base_url="https://display.example") as oauth_session:
        assert oauth_session["spotify_oauth"]["guest"] is False
        assert oauth_session["spotify_oauth"]["profile_kind"] == "household"

    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_a, **_k: FakeResponse(payload={
            "access_token": "guest-access",
            "refresh_token": "guest-refresh",
            "expires_in": 3600,
        }),
    )
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())
    callback = phone_get(web, f"/callback?code=abc&state={query['state'][0]}")
    assert callback.status_code == 302
    grant = json.loads(config_path.read_text())["spotify_profiles"]["profiles"]["account-stable"]
    assert grant["kind"] == "household"
    assert grant["expires_at"] is None
    assert grant["reauthorize_at"] == server.reauthorization_deadline(
        grant["authorized_at"]
    )
    # A successful scan is attributed to this QR code only, not every
    # Settings page which happens to observe a receiver epoch change.
    receipt = pairing["pairing_id"]
    assert receipt and receipt not in pairing["join_url"]
    assert web.get("/api/owner/overview").get_json()["last_linked_pairing_id"] == receipt
    server._observe_receiver_identity("someone-else")
    assert web.get("/api/owner/overview").get_json()["last_linked_pairing_id"] is None


def test_guest_link_cannot_replace_household_or_clear_history(client, monkeypatch):
    web, path = client
    enable_phone_pairing(path)
    server._observe_receiver_identity("receiver-user")
    # Mint a link before the household account is known. A second check at
    # persistence time must protect this account even with a live old link.
    link = web.post("/api/auth/pairing", json={"profile_kind": "guest"}).get_json()
    phone_get(web, urlsplit(link["join_url"]).path)
    state = parse_qs(urlsplit(phone_get(web, "/login").location).query)["state"][0]
    server._persist_profile_grant({
        "account_id": "account-stable", "refresh_token": "long-term",
        "kind": "household", "display_name": "Member",
    }, "receiver-user")
    before = path.read_bytes()
    denied = web.post("/api/auth/pairing", json={"profile_kind": "guest"})
    assert denied.status_code == 409 and denied.get_json()["code"] == "household_linked"
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())
    monkeypatch.setattr(server._http, "post", lambda *a, **kw: FakeResponse(payload={
        "access_token": "temporary", "refresh_token": "guest", "expires_in": 3600,
    }))
    monkeypatch.setattr(server, "_forget_spins", lambda *_: pytest.fail("history erased"))
    callback = phone_get(web, f"/callback?code=abc&state={state}")
    assert callback.status_code == 409 and callback.get_json()["code"] == "household_linked"
    assert path.read_bytes() == before and not len(server._pairing_receipts)


def test_owner_can_explicitly_mint_a_bounded_guest_pairing(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post(
        "/api/auth/pairing", json={"profile_kind": "guest"}
    )
    assert pairing.status_code == 200
    assert pairing.get_json()["profile_kind"] == "guest"
    assert phone_get(
        web, urlsplit(pairing.get_json()["join_url"]).path
    ).status_code == 302

    login = phone_get(web, "/login")
    state = parse_qs(urlsplit(login.location).query)["state"][0]
    with web.session_transaction(base_url="https://display.example") as oauth_session:
        assert oauth_session["spotify_oauth"]["profile_kind"] == "guest"
        assert oauth_session["spotify_oauth"]["guest"] is True

    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_a, **_k: FakeResponse(payload={
            "access_token": "guest-access",
            "refresh_token": "guest-refresh",
            "expires_in": 3600,
        }),
    )
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())
    callback = phone_get(web, f"/callback?code=abc&state={state}")
    assert callback.location == "/connect?auth=ok&kind=guest"

    grant = json.loads(config_path.read_text())["spotify_profiles"]["profiles"]["account-stable"]
    assert grant["kind"] == "guest"
    assert time.time() < grant["expires_at"] <= time.time() + 12 * 60 * 60 + 5
    assert grant["reauthorize_at"] == server.reauthorization_deadline(
        grant["authorized_at"]
    )


def test_pairing_rejects_unknown_profile_kind(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")

    response = web.post(
        "/api/auth/pairing", json={"profile_kind": "owner"}
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "profile_kind must be household or guest"
    assert len(server._pairing_tokens) == 0


def test_replacing_pairing_kind_invalidates_old_url_and_kiosk_reuses_owner_choice(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")

    household = web.post("/api/auth/pairing").get_json()["join_url"]
    guest = web.post(
        "/api/auth/pairing", json={"profile_kind": "guest"}
    ).get_json()["join_url"]
    assert guest != household
    assert phone_get(web, urlsplit(household).path).status_code == 400
    assert server._new_pairing_url(reuse=True) == guest

    replacement = web.post("/api/auth/pairing").get_json()["join_url"]
    assert replacement not in (household, guest)
    assert phone_get(web, urlsplit(guest).path).status_code == 400
    assert len(server._pairing_tokens) == 1
    assert phone_get(web, urlsplit(replacement).path).status_code == 302


def test_consumed_guest_pairing_keeps_guest_policy_for_kiosk_poll(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    guest = web.post(
        "/api/auth/pairing", json={"profile_kind": "guest"}
    ).get_json()["join_url"]

    assert phone_get(web, urlsplit(guest).path).status_code == 302
    assert server._kiosk_pairing["url"] is None
    assert server._kiosk_pairing["profile_kind"] == "guest"
    retained_epoch = server._kiosk_pairing["profile_epoch"]

    idle = web.get("/api/idle/playlists").get_json()
    assert idle["join_url"] not in (None, guest)
    assert server._kiosk_pairing["profile_epoch"] == retained_epoch
    assert server._kiosk_pairing["profile_kind"] == "guest"
    binding = server._pairing_tokens.get(server._kiosk_pairing["digest"])
    assert binding["profile_kind"] == "guest"

    # An explicit owner action can still replace the retained epoch policy.
    household = web.post("/api/auth/pairing").get_json()
    assert household["profile_kind"] == "household"
    assert server._kiosk_pairing["profile_kind"] == "household"


def test_owner_oauth_requests_private_library_scopes(client):
    web, _ = client
    login = web.get("/login")
    query = parse_qs(urlsplit(login.location).query)
    scope = query["scope"][0].split()
    assert "playlist-read-private" in scope
    assert "user-library-read" in scope
    with web.session_transaction() as oauth_session:
        assert oauth_session["spotify_oauth"]["guest"] is False


def test_oauth_requires_one_configured_public_origin(client):
    web, config_path = client
    config = json.loads(config_path.read_text())
    config.pop("public_base_url")
    config_path.write_text(json.dumps(config))
    missing = web.post("/api/auth/pairing")
    assert missing.status_code == 503
    assert "PUBLIC_BASE_URL" in missing.get_json()["error"]

    config["public_base_url"] = "https://display.example"
    config["redirect_uri"] = "https://other.example/callback"
    config_path.write_text(json.dumps(config))
    mismatch = web.get(
        "/login",
        headers={"X-Owner-Token": "owner-secret", "Host": "display.example"},
        environ_base=remote(),
    )
    assert mismatch.status_code == 503
    assert "share the public_base_url origin" in mismatch.get_json()["error"]


def test_phone_pairing_requires_non_loopback_https_but_owner_loopback_oauth_remains(client, monkeypatch):
    web, config_path = client
    config = json.loads(config_path.read_text())
    config["public_base_url"] = "http://127.0.0.1"
    config["redirect_uri"] = "http://127.0.0.1/callback"
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("receiver-user")

    pairing_config = server._phone_pairing_configuration()
    assert pairing_config == {"configured": False, "reason": "loopback_origin"}
    pairing = web.post(
        "/api/auth/pairing", base_url="http://127.0.0.1"
    )
    assert pairing.status_code == 503
    assert "loopback_origin" in pairing.get_json()["error"]
    # Local owner repair remains possible without weakening phone pairing.
    assert web.get("/login", base_url="http://127.0.0.1").status_code == 302

    status = web.get("/api/auth/status", base_url="http://127.0.0.1")
    assert status.get_json()["pairing"] == pairing_config
    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (True, None))
    monkeypatch.setattr(
        server, "_read_legacy_state_file", lambda: (None, "/run/state", "missing")
    )
    assert web.get("/api/health").get_json()["pairing"] == {"configured": False}
    idle = web.get("/api/idle/playlists", base_url="http://127.0.0.1").get_json()
    assert idle["pairing_error"] == "Spotify phone pairing is temporarily unavailable"
    assert "loopback" not in json.dumps(idle).lower()
    remote_idle = web.get(
        "/api/idle/playlists",
        base_url="http://127.0.0.1",
        environ_base=remote(),
    ).get_json()
    assert remote_idle["join_url"] is None
    assert remote_idle["pairing_error"] == idle["pairing_error"]
    assert "127.0.0.1" not in json.dumps(remote_idle)


def test_phone_pairing_reports_syntactic_https_configuration_state(client):
    web, config_path = client
    config = json.loads(config_path.read_text())
    config["public_base_url"] = "http://display.example"
    config["redirect_uri"] = "http://display.example/callback"
    config_path.write_text(json.dumps(config))
    assert server._phone_pairing_configuration() == {
        "configured": False,
        "reason": "https_required",
    }

    enable_phone_pairing(config_path)
    assert server._phone_pairing_configuration() == {
        "configured": True,
        "reason": None,
    }
    assert web.get("/api/auth/status").get_json()["pairing"] == {
        "configured": True,
        "reason": None,
    }


def test_oauth_accepts_explicit_https_reverse_proxy_origin(client, monkeypatch):
    web, config_path = client
    config = json.loads(config_path.read_text())
    config["public_base_url"] = "https://display.example"
    config.pop("redirect_uri", None)
    config_path.write_text(json.dumps(config))
    login = web.get(
        "/login",
        headers={"X-Owner-Token": "owner-secret", "Host": "display.example"},
        environ_base=remote(),
    )
    assert login.status_code == 302
    query = parse_qs(urlsplit(login.location).query)
    assert query["redirect_uri"] == ["https://display.example/callback"]

    monkeypatch.setattr(server, "control_playback", lambda _action: (True, "ok"))
    monkey_response = web.post(
        "/api/control/next",
        headers={"Origin": "https://display.example", "Host": "127.0.0.1:5000"},
        environ_base=remote(),
    )
    assert monkey_response.status_code == 200


def test_secure_cookie_uses_public_base_not_redirect_alone(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config.pop("public_base_url", None)
    config["redirect_uri"] = "https://display.example/callback"
    config_path.write_text(json.dumps(config))
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    try:
        server._configure_cookie_security()
        assert server.app.config["SESSION_COOKIE_SECURE"] is False
        config["public_base_url"] = "https://display.example"
        config_path.write_text(json.dumps(config))
        server._configure_cookie_security()
        assert server.app.config["SESSION_COOKIE_SECURE"] is True
    finally:
        server.app.config["SESSION_COOKIE_SECURE"] = False


@pytest.mark.parametrize("redirect_uri", [
    "http://localhost/not-callback",
    "http://localhost/callback/",
    "http://localhost/callback?",
    "http://localhost/callback#",
    "http://localhost/callback?next=1",
    "http://localhost/callback#fragment",
])
def test_oauth_redirect_requires_exact_callback_path(client, redirect_uri):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["redirect_uri"] = redirect_uri
    config_path.write_text(json.dumps(config))
    with pytest.raises(server.OAuthOriginError, match="exactly"):
        server.get_oauth_redirect_uri()


def test_oauth_redirect_accepts_plain_callback_without_query(client):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["redirect_uri"] = "http://localhost/callback"
    config_path.write_text(json.dumps(config))
    assert server.get_oauth_redirect_uri() == "http://localhost/callback"


@pytest.mark.parametrize("public_base_url", [
    "http://localhost?",
    "http://localhost#",
    "http://localhost/?",
    "http://localhost/#",
])
def test_oauth_public_base_rejects_empty_delimiters(client, public_base_url):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["public_base_url"] = public_base_url
    config_path.write_text(json.dumps(config))
    with pytest.raises(server.OAuthOriginError, match="bare"):
        server.get_oauth_public_base_url()


def test_ttl_cache_pop_cannot_return_expired_value(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(server.time, "time", lambda: now[0])
    cache = server.BoundedTTLCache(2, 10)
    cache.set("nonce", True)
    now[0] = 111.0
    assert cache.pop("nonce", None) is None


def test_remote_sensitive_routes_require_owner_token(client):
    web, _ = client
    assert web.get("/api/crate", environ_base=remote()).status_code == 401
    authorized = web.get(
        "/api/wled/status",
        headers={"Authorization": "Bearer owner-secret"},
        environ_base=remote(),
    )
    assert authorized.status_code == 200


def test_owner_session_is_revoked_when_owner_token_rotates(client):
    web, config_path = client
    login = web.post(
        "/api/auth/owner",
        json={"token": "owner-secret"},
        environ_base=remote(),
    )
    assert login.status_code == 200
    assert web.get("/api/auth/status", environ_base=remote()).status_code == 200
    with web.session_transaction() as owner_session:
        serialised = json.dumps(dict(owner_session))
        assert "owner_token_binding" in owner_session
        assert "owner-secret" not in serialised
        assert owner_session.get("owner") is None

    config = json.loads(config_path.read_text())
    config["security"]["owner_token"] = "rotated-owner-secret"
    config_path.write_text(json.dumps(config))

    assert web.get("/api/auth/status", environ_base=remote()).status_code == 401


def test_loopback_owner_trust_rejects_non_loopback_host_get_and_post(client):
    web, _ = client
    rebound = {"REMOTE_ADDR": "127.0.0.1", "HTTP_HOST": "attacker.example"}
    assert web.get("/api/crate", environ_overrides=rebound).status_code == 401
    assert web.post(
        "/api/wled/devices",
        json={"devices": []},
        environ_overrides=rebound,
    ).status_code == 401
    assert web.post(
        "/api/backlight",
        json={"percent": 20},
        environ_overrides=rebound,
    ).status_code == 403


def test_reverse_proxy_markers_disqualify_implicit_loopback_owner(client):
    web, _ = client
    proxied = {
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": "127.0.0.1:5000",
        "HTTP_X_FORWARDED_FOR": "192.168.24.40",
        "HTTP_X_FORWARDED_PROTO": "https",
    }
    assert web.get("/api/crate", environ_overrides=proxied).status_code == 401
    assert web.post(
        "/api/backlight",
        json={"percent": 20},
        environ_overrides=proxied,
    ).status_code == 403


def test_reverse_proxy_preserved_public_host_is_not_implicit_owner(client):
    web, _ = client
    proxied = {
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": "display.example",
    }
    assert web.get("/api/crate", environ_overrides=proxied).status_code == 401


def test_auth_api_responses_are_never_cached(client):
    web, _ = client
    for response in (
        web.get("/api/auth/status"),
        web.post("/api/auth/pairing"),
        web.post("/api/auth/owner", json={"token": "wrong"}),
    ):
        assert response.headers["Cache-Control"] == "no-store"


def test_idle_playlist_response_is_never_cached(client):
    web, _ = client
    response = web.get("/api/idle/playlists")
    assert response.headers["Cache-Control"] == "no-store"


def test_idle_playlists_drop_private_data_if_reauthorization_becomes_due_at_end(
    client, monkeypatch
):
    web, config_path = client
    store_profile(config_path)
    server._observe_receiver_identity("receiver-user")
    launcher_calls = []
    context_checks = 0

    def launcher(include_private=True, **_kwargs):
        launcher_calls.append(include_private)
        item = "secret-private" if include_private else "house-pick"
        return {"playlists": [{"id": item}], "title": "Crate"}

    original_context_is_current = server._crate_context_is_current

    def context_is_current(context):
        nonlocal context_checks
        context_checks += 1
        if context_checks == 2:
            mark_profile_reauth_due(config_path)
        return original_context_is_current(context)

    monkeypatch.setattr(server, "idle_launcher_payload", launcher)
    monkeypatch.setattr(server, "_crate_context_is_current", context_is_current)

    payload = web.get("/api/idle/playlists").get_json()

    assert context_checks == 2
    assert launcher_calls == [True, False]
    assert payload["profile_state"] == "reauth_required"
    assert payload["playlists"] == [{"id": "house-pick"}]
    assert "secret-private" not in json.dumps(payload)


def test_idle_linked_profile_does_not_auto_mint_another_pairing(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    store_profile(config_path)
    server._observe_receiver_identity("receiver-user")
    monkeypatch.setattr(
        server,
        "idle_launcher_payload",
        lambda **_kwargs: {"playlists": [], "title": "Your playlists"},
    )

    payload = web.get("/api/idle/playlists").get_json()

    assert payload["profile_state"] == "linked"
    assert payload["join_url"] is None
    assert len(server._pairing_tokens) == 0
    assert server._kiosk_pairing["url"] is None


def test_cross_site_mutation_is_rejected_before_control(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "control_playback", lambda _action: pytest.fail("must not control"))
    response = web.post(
        "/api/control/next",
        headers={"Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403


def test_gesture_rate_limits_allow_final_volume_and_backlight_values(client, monkeypatch):
    web, _ = client

    def fake_request(url, **_kwargs):
        if url.endswith("/status"):
            return FakeResponse(payload={"volume_steps": 100})
        return FakeResponse(status_code=200)

    monkeypatch.setattr(server._http, "get", fake_request)
    monkeypatch.setattr(server._http, "post", fake_request)
    for percent in range(60):
        response = web.post("/api/control/volume", json={"percent": percent})
        assert response.status_code == 200
    assert response.get_json()["percent"] == 59

    class FakeBacklight:
        def set_percent(self, percent):
            return {"percent": int(percent)}

        def set_idle(self):
            return {"mode": "idle"}

        def set_active(self):
            return {"mode": "active"}

    monkeypatch.setattr(server, "_get_backlight_controller", lambda: FakeBacklight())
    for percent in range(60):
        response = web.post("/api/backlight", json={"percent": percent})
        assert response.status_code == 200
    assert response.get_json()["percent"] == 59
    assert server._mutation_rate_policy("/api/wled/devices") == (10, 60)


@pytest.mark.parametrize("device,error_fragment", [
    ({"host": "192.168.24.67", "pixel_count": "oops"}, "integer"),
    ({"host": "192.168.24.67", "pixel_count": 2049}, "between"),
    ({"host": "8.8.8.8", "pixel_count": 46}, "local network"),
])
def test_wled_validation_rejects_bad_devices(client, device, error_fragment):
    web, _ = client
    response = web.post("/api/wled/devices", json={"devices": [device]})
    assert response.status_code == 400
    assert error_fragment in response.get_json()["error"]


def test_wled_update_preserves_bounded_render_fields_atomically(client):
    web, config_path = client
    device = {
        "host": "wled.local",
        "name": "Record halo",
        "pixel_count": 256,
        "reverse": True,
        "phase_offset": -0.25,
        "brightness": 0.7,
        "gamma": 2.2,
    }
    response = web.post("/api/wled/devices", json={"devices": [device], "enabled": True})
    assert response.status_code == 204
    assert json.loads(config_path.read_text())["wled"]["devices"] == [device]
    assert os.stat(config_path).st_mode & 0o777 == 0o600
    assert web.get("/api/wled/status").get_json()["devices"] == [device]


def test_lighting_editor_detects_concurrent_writes_and_removes_last_light(client):
    web, path = client
    initial = web.get("/api/wled/status").get_json()["revision"]
    body = {"devices": [{"host": "desk.local"}], "enabled": True, "revision": initial}
    first = web.post("/api/wled/devices", json=body)
    assert first.status_code == 200 and first.get_json()["revision"] != initial
    saved = path.read_bytes()
    conflict = web.post("/api/wled/devices", json={**body, "devices": []})
    assert conflict.status_code == 409 and conflict.get_json()["code"] == "lighting_changed"
    assert path.read_bytes() == saved
    server.update_config(lambda cfg: cfg.update(guest_session_hours=2))
    second = web.post("/api/wled/devices", json={
        "devices": [], "enabled": True, "revision": first.get_json()["revision"],
    })
    assert second.status_code == 200
    assert second.get_json()["revision"] == web.get("/api/wled/status").get_json()["revision"]
    assert json.loads(path.read_text())["wled"]["enabled"] is False
    assert web.post("/api/wled/devices", json={"devices": [
        {"host": "Desk.local"}, {"host": "desk.local"},
    ]}).status_code == 400


def test_lighting_status_only_reports_active_hue_when_fresh(client, tmp_path, monkeypatch):
    web, _ = client
    path = tmp_path / "wled-runtime.json"
    monkeypatch.setattr(server, "WLED_STATUS_FILE", str(path))
    for age, expected in [(1, True), (60, False)]:
        path.write_text(json.dumps({
            "schema_version": 1, "updated_unix": time.time() - age,
            "hue_follow": {"device": "desk.local", "light_id": 5, "active": True, "rgb": [0, 0, 0]},
        }))
        assert web.get("/api/wled/status").get_json()["hue_follow"] == {
            "host": "desk.local", "active": expected, "enabled": True, "light_id": 5, "stale": not expected,
        }


def test_wled_discovery_is_owner_scoped_and_requests_scan(client, monkeypatch):
    web, _ = client
    requested = []
    monkeypatch.setattr(server, "_request_wled_scan", lambda: requested.append(True))
    server._wled_record_device("Record halo", "192.168.24.67", 80, 120)

    unauthorized = web.get("/api/wled/discovered", environ_base=remote())
    assert unauthorized.status_code == 401
    assert requested == []

    response = web.get("/api/wled/discovered")
    assert response.status_code == 200
    assert requested == [True]
    assert response.get_json()["devices"] == [{
        "ip": "192.168.24.67",
        "name": "Record halo",
        "pixel_count": 120,
        "port": 80,
    }]


def test_wled_discovery_collapses_configured_name_and_address_by_mac(client):
    _web, _ = client
    # Configured mDNS name answers first (the scan probes configured hosts
    # first), then the subnet sweep reaches the same strip by address.
    server._wled_record_device("MUSHROOM", "mushroom.local", 80, 162, mac="44:1D:64:5B:E0:54", preferred=True)
    server._wled_record_device("MUSHROOM", "192.168.24.52", 80, 162, mac="441d645be054")
    assert [d["ip"] for d in server._wled_active_devices()] == ["mushroom.local"]

    # Reverse arrival order: the configured form still replaces the address.
    server._wled_devices.clear()
    server._wled_record_device("MUSHROOM", "192.168.24.52", 80, 162, mac="441d645be054")
    server._wled_record_device("MUSHROOM", "mushroom.local", 80, 162, mac="441d645be054", preferred=True)
    assert [d["ip"] for d in server._wled_active_devices()] == ["mushroom.local"]

    # Two unconfigured sightings of one strip collapse to the latest address.
    server._wled_devices.clear()
    server._wled_record_device("Halo", "192.168.24.60", 80, 46, mac="08f9e0e0eef0")
    server._wled_record_device("Halo", "192.168.24.61", 80, 46, mac="08f9e0e0eef0")
    assert [d["ip"] for d in server._wled_active_devices()] == ["192.168.24.61"]

    # Firmware without a MAC keeps the old address-keyed behaviour.
    server._wled_devices.clear()
    server._wled_record_device("Old", "192.168.24.70", 80, 30)
    server._wled_record_device("Old", "192.168.24.71", 80, 30)
    assert sorted(d["ip"] for d in server._wled_active_devices()) == ["192.168.24.70", "192.168.24.71"]


def test_wled_probe_returns_mac_and_scan_marks_configured_hosts_preferred(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["wled"] = {"enabled": True, "devices": [
        {"name": "MUSHROOM", "host": "mushroom.local", "pixel_count": 162},
    ]}
    config_path.write_text(json.dumps(config))
    monkeypatch.setenv("WLED_SCAN_CIDR", "192.168.24.0/30")
    monkeypatch.setattr(server, "get_local_ip", lambda: "192.168.24.1")

    def probe(host):
        if host in ("mushroom.local", "192.168.24.2"):
            return ("MUSHROOM", host, 80, 162, "441d645be054")
        return None

    monkeypatch.setattr(server, "_probe_wled", probe)
    server._scan_wled_lan_batch(None, 0)
    assert [d["ip"] for d in server._wled_active_devices()] == ["mushroom.local"]


def test_wled_scan_claim_requires_recent_demand_and_is_single_flight(client):
    _web, _ = client
    assert server._claim_wled_scan(now=100) is False

    server._request_wled_scan(now=100)
    assert server._claim_wled_scan(now=100) is True
    assert server._claim_wled_scan(now=101) is False

    server._finish_wled_scan()
    assert server._claim_wled_scan(now=105) is False
    # The short demand window expires before another interval is due, leaving
    # the worker dormant until the UI asks again.
    assert server._wled_scan_wait_timeout(now=111) is None
    assert server._claim_wled_scan(now=131) is False

    server._request_wled_scan(now=131)
    assert server._claim_wled_scan(now=131) is True
    server._finish_wled_scan()


def test_wled_discovery_cache_retains_then_evicts_by_ttl(client, monkeypatch):
    _web, _ = client
    now = [100.0]
    monkeypatch.setattr(server.time, "time", lambda: now[0])
    server._wled_record_device("Record halo", "192.168.24.67", 80, 120)
    now[0] += server.WLED_DEVICE_TTL_SECONDS - 1
    assert server._wled_active_devices()[0]["ip"] == "192.168.24.67"
    now[0] += 2
    assert server._wled_active_devices() == []


def test_wled_scan_batch_caps_total_probe_work(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["wled"] = {
        "devices": [{"host": "record-halo.local", "pixel_count": 120}],
    }
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(server, "get_local_ip", lambda: "192.168.24.10")
    monkeypatch.setattr(
        server,
        "_local_scan_network",
        lambda: server.ipaddress.ip_network("192.168.24.0/22"),
    )
    probed = []

    def probe(host):
        probed.append(host)
        return None

    class InlineExecutor:
        def __init__(self, max_workers):
            assert max_workers == server.WLED_PROBE_CONCURRENCY

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def map(self, function, targets):
            return [function(target) for target in targets]

    monkeypatch.setattr(server, "_probe_wled", probe)
    monkeypatch.setattr(server.concurrent.futures, "ThreadPoolExecutor", InlineExecutor)

    network, cursor = server._scan_wled_lan_batch(None, 0)
    assert network == server.ipaddress.ip_network("192.168.24.0/22")
    assert len(probed) <= server.WLED_SCAN_BATCH_SIZE
    assert probed[0] == "record-halo.local"
    assert cursor == server.WLED_SCAN_BATCH_SIZE - 1


def test_manual_wled_config_cannot_expand_scan_budget(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["wled"] = {
        "devices": [
            {"host": f"strip-{index}.local", "pixel_count": 30}
            for index in range(server.WLED_SCAN_BATCH_SIZE + 50)
        ],
    }
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(server, "get_local_ip", lambda: "192.168.24.10")
    monkeypatch.setattr(
        server,
        "_local_scan_network",
        lambda: server.ipaddress.ip_network("192.168.24.0/22"),
    )
    probed = []

    class InlineExecutor:
        def __init__(self, max_workers):
            assert max_workers == server.WLED_PROBE_CONCURRENCY

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def map(self, function, targets):
            return [function(target) for target in targets]

    monkeypatch.setattr(server, "_probe_wled", lambda host: probed.append(host))
    monkeypatch.setattr(server.concurrent.futures, "ThreadPoolExecutor", InlineExecutor)

    server._scan_wled_lan_batch(None, 0)

    assert len(server._wled_config_devices(server.load_config()["wled"])) == server.MAX_WLED_DEVICES
    assert len(probed) <= server.WLED_SCAN_BATCH_SIZE


def test_wled_scanner_start_is_idempotent_and_does_not_scan_eagerly(client, monkeypatch):
    _web, _ = client
    threads = []

    class DormantThread:
        def __init__(self, *, target, name, daemon):
            threads.append((target, name, daemon))

        def start(self):
            # A real thread will enter the condition wait. Not invoking target
            # here also proves startup itself does not perform a synchronous
            # LAN scan in the request path.
            return None

    monkeypatch.setattr(server.threading, "Thread", DormantThread)
    assert server._start_wled_lan_scanner() is True
    assert server._start_wled_lan_scanner() is False
    assert len(threads) == 1
    assert threads[0][1:] == ("wled-lan-scan", True)


def test_request_body_limit(client):
    web, _ = client
    response = web.post(
        "/api/wled/devices",
        data=json.dumps({"devices": [], "padding": "x" * (70 * 1024)}),
        content_type="application/json",
    )
    assert response.status_code == 413


def test_malformed_config_is_visible_and_never_overwritten(client, monkeypatch):
    web, config_path = client
    original = b'{"client_id": "still-here", BROKEN'
    config_path.write_bytes(original)
    assert server.config_status() == {
        "ok": False,
        "state": "malformed",
        "writable": False,
    }

    write = web.post("/api/wled/devices", json={"devices": []})
    assert write.status_code == 503
    assert write.get_json()["config"]["state"] == "malformed"
    assert config_path.read_bytes() == original

    old_secret = server.app.secret_key
    try:
        server._configure_session_secret()
        assert config_path.read_bytes() == original
        assert server.app.secret_key != old_secret
    finally:
        server.app.secret_key = old_secret

    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (True, None))
    monkeypatch.setattr(server, "_read_legacy_state_file", lambda: (None, "/run/state", "missing"))
    health = web.get("/api/health")
    assert health.status_code == 503
    assert health.get_json()["config"] == {
        "ok": False,
        "state": "malformed",
        "writable": False,
    }
    diagnostics = web.get("/api/diagnostics")
    assert diagnostics.status_code == 200
    assert diagnostics.get_json()["config"]["state"] == "malformed"
    assert config_path.read_bytes() == original


def test_missing_config_is_distinct_and_can_be_initialized(client):
    _web, config_path = client
    config_path.unlink()
    assert server.config_status()["state"] == "missing"
    server.update_config(lambda config: config.__setitem__("created", True))
    assert json.loads(config_path.read_text()) == {"created": True}


def test_wrong_typed_config_sections_are_normalized_before_consumers(client, monkeypatch):
    web, config_path = client
    config_path.write_text(json.dumps({
        "client_id": ["wrong"],
        "client_secret": {"wrong": True},
        "refresh_token": ["wrong"],
        "public_base_url": "http://localhost",
        "legacy_web_api_device_id": ["wrong"],
        "allow_web_api_control_fallback": "true",
        "guest_session_hours": [12],
        "security": [],
        "spotify_session": ["wrong"],
        "wled": {"host": ["wrong"], "devices": {"wrong": True}, "enabled": "true"},
        "backlight": "wrong",
    }))
    normalized = server.load_config()
    assert all(isinstance(normalized[name], dict) for name in (
        "security", "spotify_session", "wled", "backlight"
    ))
    assert normalized["client_id"] == ""
    assert normalized["legacy_web_api_device_id"] == ""
    assert normalized["allow_web_api_control_fallback"] is False
    assert normalized["guest_session_hours"] == 12

    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (True, None))
    assert web.get("/api/auth/status").status_code == 200
    assert web.get("/api/wled/status").status_code == 200
    assert web.get("/api/diagnostics").status_code == 200
    assert server.get_user_token() is None

    # A mutable route writes the normalized mapping rather than crashing or
    # preserving a poison section for the next process restart.
    assert web.post("/api/wled/devices", json={"devices": []}).status_code == 204
    persisted = json.loads(config_path.read_text())
    assert isinstance(persisted["spotify_session"], dict)
    assert isinstance(persisted["wled"], dict)


def test_invalid_backlight_config_is_safely_coerced_before_construction(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["backlight"] = {
        "enabled": "false",
        "initial_percent": 12.5,
        "idle_percent": "not-a-number",
        "safe_max_percent": float("nan"),
    }
    # json.dumps emits NaN for compatibility with the stdlib parser used here.
    config_path.write_text(json.dumps(config))
    captured = {}
    fake = object()

    def construct(value):
        captured.update(value["backlight"])
        return fake

    monkeypatch.setattr(server.BacklightController, "from_application_config", construct)
    assert server._get_backlight_controller() is fake
    assert captured["enabled"] is False
    assert captured["initial_percent"] == 12
    assert captured["idle_percent"] == 10
    assert captured["safe_max_percent"] == 80


def test_background_startup_retries_only_failed_component(client, monkeypatch):
    _web, _ = client
    calls = []

    class FlakyBacklight:
        attempts = 0

        def start(self):
            self.attempts += 1
            calls.append("backlight")
            if self.attempts == 1:
                raise RuntimeError("temporary failure")

    backlight = FlakyBacklight()
    monkeypatch.setattr(server, "_get_backlight_controller", lambda: backlight)
    monkeypatch.setattr(server, "_start_wled_lan_scanner", lambda: calls.append("wled"))
    monkeypatch.setattr(server, "_rebuild_crate_async", lambda: calls.append("crate"))
    monkeypatch.setattr(server, "_ensure_event_monitor", lambda: calls.append("events"))

    server._start_background_services()
    assert server._background_started is False
    assert calls == ["backlight", "wled", "crate", "events"]
    server._start_background_services()
    assert server._background_started is True
    assert calls == ["backlight", "wled", "crate", "events", "backlight"]


def test_explicit_album_is_rejected_until_current_album_is_known(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "current_album_id", lambda: None)
    monkeypatch.setattr(server, "lookup_album_tracks", lambda _album: pytest.fail("must not proxy"))
    response = web.get("/api/album/tracks?album_id=arbitrary")
    assert response.status_code == 409


def test_web_api_fallback_is_disabled_by_default(client, monkeypatch):
    _web, _ = client
    monkeypatch.setattr(server, "control_playback_local", lambda _action: (False, "unavailable"))
    monkeypatch.setattr(server, "control_playback_web_api", lambda _action: pytest.fail("wrong-device fallback"))
    assert server.control_playback("next") == (False, "unavailable")


def test_stale_fallback_does_not_report_healthy(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (False, None))
    stale = {
        "timestamp": time.time() - 600,
        "event": "paused",
        "track_id": "track",
        "is_playing": False,
    }
    monkeypatch.setattr(server, "_read_legacy_state_file", lambda: (stale, "/run/state.json", None))
    response = web.get("/api/health")
    assert response.status_code == 503
    assert response.get_json()["raspotify_state"]["stale_reason"] == "paused_state_too_old"


def test_now_playing_distinguishes_receiver_outage_from_idle(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "read_playback_state_with_availability", lambda: (None, False))
    outage = web.get("/api/now-playing")
    assert outage.status_code == 503
    monkeypatch.setattr(server, "read_playback_state_with_availability", lambda: (None, True))
    assert web.get("/api/now-playing").status_code == 204


@pytest.mark.parametrize("payload", [
    [],
    {},
    {"track": []},
    {"track": {"uri": "spotify:track:x", "artist_names": "Artist"}},
    {"track": {"uri": "spotify:track:x", "artist_names": [], "duration": "180000"}},
    {"track": {"uri": "spotify:track:x", "artist_names": []}, "paused": "false"},
])
def test_go_librespot_wrong_schema_degrades_to_unavailable(client, monkeypatch, payload):
    web, _ = client
    monkeypatch.setattr(server._http, "get", lambda *_a, **_k: FakeResponse(payload=payload))
    monkeypatch.setattr(
        server,
        "_read_legacy_state_file",
        lambda: (None, "/run/spotify-display/spotify-state.json", "state_file_missing"),
    )
    assert server.read_go_librespot_state() == (False, None)
    response = web.get("/api/now-playing")
    assert response.status_code == 503


def test_go_librespot_valid_numeric_schema_is_normalized(client, monkeypatch):
    _web, _ = client
    payload = {
        "paused": False,
        "buffering": False,
        "volume": 25,
        "volume_steps": 50,
        "track": {
            "uri": "spotify:track:abc",
            "name": "Song",
            "artist_names": ["Artist"],
            "album_name": "Album",
            "duration": 180000.0,
            "position": 1234.0,
        },
    }
    monkeypatch.setattr(server._http, "get", lambda *_a, **_k: FakeResponse(payload=payload))
    available, state = server.read_go_librespot_state()
    assert available is True
    assert state["progress_ms"] == 1234
    assert state["item"]["duration_ms"] == 180000
    assert state["device"]["volume_percent"] == 50


def test_volume_control_tolerates_wrong_receiver_status_shape(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: FakeResponse(payload=["wrong-shape"]),
    )
    sent = []
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **kwargs: sent.append(kwargs["json"]) or FakeResponse(),
    )

    response = web.post("/api/control/volume", json={"percent": 50})

    assert response.status_code == 200
    assert sent == [{"volume": 50}]


@pytest.mark.parametrize("payload", [
    [],
    {},
    {"items": "wrong-shape"},
    {"items": [None, "bad", {"uri": []}]},
])
def test_private_crate_fetchers_tolerate_wrong_upstream_shapes(client, monkeypatch, payload):
    web, _ = client
    monkeypatch.setattr(server, "get_user_token", lambda: "user-token")
    monkeypatch.setattr(server, "get_client_token", lambda: "client-token")
    monkeypatch.setattr(server, "load_idle_playlists", lambda: [])
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: FakeResponse(payload=payload),
    )

    assert server.fetch_user_playlists() == []
    assert server.fetch_saved_albums() == []
    assert server.fetch_artist_albums("artist") == []
    assert web.get("/api/idle/playlists").status_code == 200


def test_album_track_pagination_never_follows_upstream_url(client, monkeypatch):
    _web, _ = client
    monkeypatch.setattr(server, "get_client_token", lambda: "client-token")
    requested = []

    def fetch(url, **kwargs):
        requested.append((url, kwargs["params"]))
        return FakeResponse(payload={
            "items": [{"uri": "spotify:track:safe", "name": "Safe"}],
            "next": "https://attacker.example/steal-token",
        })

    monkeypatch.setattr(server._http, "get", fetch)

    tracks = server.lookup_album_tracks("album-id")

    assert [track["uri"] for track in tracks] == ["spotify:track:safe"]
    assert requested == [(
        f"{server.SPOTIFY_API_BASE}/albums/album-id/tracks",
        {"limit": 50, "offset": 0},
    )]


def test_lyrics_are_current_track_scoped_and_cached(client, monkeypatch):
    web, _ = client
    state = {
        "is_playing": True,
        "item": {
            "id": "track-1",
            "name": "Song",
            "artists": [{"name": "One"}, {"name": "Two"}],
            "album": {"name": "Record"},
        },
    }
    monkeypatch.setattr(server, "read_playback_state", lambda: state)
    calls = []
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *args, **kwargs: calls.append((args, kwargs)) or FakeResponse(payload={"syncedLyrics": "[00:01]Hi"}),
    )
    url = "/api/lyrics?track=Song&artist=One%2C%20Two&album=Record&duration=180"
    assert web.get(url).get_json()["cached"] is False
    assert web.get(url).get_json()["cached"] is True
    assert len(calls) == 1
    assert web.get("/api/lyrics?track=Other&artist=One").status_code == 409


def test_lyrics_circuit_breaker_stops_repeated_timeouts(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "read_playback_state", lambda: {
        "item": {"id": "track-1", "name": "Song", "artists": [{"name": "Artist"}], "album": {}}
    })
    calls = []

    def timeout(*_args, **_kwargs):
        calls.append(True)
        raise server.requests.Timeout("slow")

    monkeypatch.setattr(server._http, "get", timeout)
    url = "/api/lyrics?track=Song&artist=Artist&duration=180"
    for _ in range(3):
        assert web.get(url).get_json()["status"] == "upstream_error"
    assert web.get(url).get_json()["status"] == "temporarily_unavailable"
    assert len(calls) == 3


def test_lyrics_same_track_requests_are_singleflight(client, monkeypatch):
    _web, _ = client
    state = {
        "item": {"id": "track-1", "name": "Song", "artists": [{"name": "Artist"}], "album": {}}
    }
    monkeypatch.setattr(server, "read_playback_state", lambda: state)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def fetch(*_args, **_kwargs):
        calls.append(True)
        started.set()
        assert release.wait(2)
        return FakeResponse(payload={"syncedLyrics": "[00:01]Hi"})

    monkeypatch.setattr(server._http, "get", fetch)
    results = []
    leader = threading.Thread(target=lambda: results.append(
        server.app.test_client().get("/api/lyrics?track=Song&artist=Artist")
    ))
    leader.start()
    assert started.wait(1)
    duplicate = server.app.test_client().get("/api/lyrics?track=Song&artist=Artist")
    assert duplicate.status_code == 503  # the page retries anything but a 2xx
    assert duplicate.headers["Retry-After"] == "1"
    assert duplicate.get_json()["status"] == "pending"
    release.set()
    leader.join(2)
    assert results[0].status_code == 200
    assert len(calls) == 1


def test_cold_crate_build_is_singleflight(client, monkeypatch):
    _web, _ = client
    entered = threading.Event()
    calls = []

    def build(*_args, **_kwargs):
        calls.append(True)
        entered.set()
        time.sleep(0.1)
        return {"sections": [{"id": "house", "items": []}]}

    monkeypatch.setattr(server, "_build_crate_payload", build)
    results = []
    first = threading.Thread(target=lambda: results.append(server.crate_payload()))
    second = threading.Thread(target=lambda: results.append(server.crate_payload()))
    first.start()
    assert entered.wait(1)
    second.start()
    first.join(2)
    second.join(2)
    assert len(calls) == 1
    assert len(results) == 2


def test_old_account_crate_build_cannot_repopulate_after_invalidation(client, monkeypatch):
    _web, _ = client
    started = threading.Event()
    release = threading.Event()

    def old_account_build(*_args, **_kwargs):
        started.set()
        assert release.wait(2)
        return {"sections": [{"id": "private-old-account", "items": [{"id": "secret"}]}]}

    monkeypatch.setattr(server, "_build_crate_payload", old_account_build)
    server._rebuild_crate_async()
    assert started.wait(1)
    generation = server._account_generation
    server._clear_user_caches()
    assert server._account_generation == generation + 1
    release.set()
    deadline = time.time() + 2
    while server._crate_building and time.time() < deadline:
        time.sleep(0.01)
    assert server._crate_building is False
    assert server._crate_cache["payload"] is None


def test_user_token_refresh_is_singleflight(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {"account-stable": {
        "account_id": "account-stable",
        "display_name": "Listener",
        "refresh_token": "refresh",
        "kind": "owner",
        "connected_at": time.time(),
        "expires_at": None,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["receiver-user"],
    }}}
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("receiver-user")
    calls = []

    def refresh(*_args, **_kwargs):
        calls.append(True)
        time.sleep(0.05)
        return FakeResponse(payload={"access_token": "shared", "expires_in": 3600})

    monkeypatch.setattr(server._http, "post", refresh)
    results = []
    threads = [threading.Thread(target=lambda: results.append(server.get_user_token())) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
    assert results == ["shared"] * 5
    assert len(calls) == 1


def test_expired_guest_grant_is_removed_without_refresh(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config.update({
        "refresh_token": "expired",
        "spotify_session": {"kind": "guest", "expires_at": time.time() - 1},
    })
    config_path.write_text(json.dumps(config))
    monkeypatch.setattr(server._http, "post", lambda *_a, **_k: pytest.fail("must not refresh"))
    assert server.get_user_token() is None
    saved = json.loads(config_path.read_text())
    assert "refresh_token" not in saved
    assert "spotify_session" not in saved


def test_legacy_owner_future_cutoff_is_preserved_and_enforced(client):
    _web, config_path = client
    cutoff = time.time() + 3600
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {"legacy-account": {
        "account_id": "legacy-account",
        "display_name": "Legacy",
        "refresh_token": "legacy-refresh",
        "kind": "owner",
        "connected_at": 1,
        "expires_at": cutoff,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["legacy-alias"],
    }}}
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("legacy-alias")

    migrated = server._profile_by_id("legacy-account")
    assert migrated["kind"] == "household"
    assert migrated["expires_at"] == cutoff
    assert server._receiver_context()["profile_state"] == "linked"
    assert server._grant_is_expired(migrated, now=cutoff - 1) is False
    assert server._grant_is_expired(migrated, now=cutoff) is True


def test_already_expired_legacy_owner_is_removed_without_refresh(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {"legacy-account": {
        "account_id": "legacy-account",
        "display_name": "Legacy",
        "refresh_token": "legacy-refresh",
        "kind": "owner",
        "connected_at": 1,
        "expires_at": time.time() - 1,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["legacy-alias"],
    }}}
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("legacy-alias")
    monkeypatch.setattr(
        server._http, "post", lambda *_a, **_k: pytest.fail("must not refresh")
    )

    assert server.get_user_token() is None
    saved = json.loads(config_path.read_text())
    assert "legacy-account" not in saved["spotify_profiles"]["profiles"]
    assert server._receiver_context()["profile_state"] == "unlinked"


def test_manual_refresh_token_removal_invalidates_cached_access(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {"account-stable": {
        "account_id": "account-stable",
        "display_name": "Listener",
        "refresh_token": "refresh",
        "kind": "owner",
        "connected_at": time.time(),
        "expires_at": None,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["receiver-user"],
    }}}
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("receiver-user")
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_a, **_k: FakeResponse(payload={"access_token": "access", "expires_in": 3600}),
    )
    assert server.get_user_token() == "access"
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {}}
    config_path.write_text(json.dumps(config))
    assert server.get_user_token() is None


def test_sse_signal_supports_tracks_without_spotify_id(client):
    # The client fixture isolates CONFIG_FILE and resets the receiver
    # identity; without it this read the live config.json on the Pi and
    # reported the household profile as linked.
    signal = server._playback_event_signal({
        "is_playing": True,
        "progress_ms": 12345,
        "item": {"id": None, "uri": "local:track:1", "name": "Local track"},
    })
    assert signal == {
        "active": True,
        "track_id": "local:track:1",
        "is_playing": True,
        "is_buffering": False,
        "progress_bucket": 1,
        "receiver_available": True,
        "profile_state": "no_receiver",
        "profile_epoch": "test-receiver-epoch",
    }


def test_sse_client_cap_rejects_exhaustion_and_releases_slots(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "MAX_SSE_CLIENTS", 2)
    monkeypatch.setattr(server, "_ensure_event_monitor", lambda: None)
    lan = web.get("/api/events", buffered=False, environ_base=remote())
    assert lan.status_code == 200
    # The remaining slot is the kiosk's, however many LAN tabs ask for it.
    rejected = web.get("/api/events", environ_base=remote())
    assert rejected.status_code == 503
    assert rejected.headers["Retry-After"] == "10"
    kiosk = web.get("/api/events", buffered=False)
    assert kiosk.status_code == 200
    lan.close()
    replacement = web.get("/api/events", buffered=False, environ_base=remote())
    assert replacement.status_code == 200
    replacement.close()
    kiosk.close()
    assert not server._event_streams


def test_reloaded_kiosk_page_supersedes_its_own_unreaped_stream(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "MAX_SSE_CLIENTS", 2)
    monkeypatch.setattr(server, "_ensure_event_monitor", lambda: None)
    lan = web.get("/api/events", buffered=False, environ_base=remote())
    old = web.get("/api/events", buffered=False)
    old_events = iter(old.response)
    next(old_events)  # connected and now waiting for the next change

    new = web.get("/api/events", buffered=False)

    assert new.status_code == 200
    started = time.monotonic()
    assert list(old_events) == []  # ended at once, not at the next keepalive
    assert time.monotonic() - started < 2
    assert len(server._event_streams) == 2
    assert b"event: playback" in next(iter(new.response))
    for response in (lan, old, new):
        response.close()
    assert not server._event_streams


def test_receiver_username_selects_context_but_is_never_public(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "queue_track_enrichment", lambda _track_id: None)
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: FakeResponse(payload=receiver_status("PrivateAlias")),
    )

    response = web.get("/api/now-playing")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["profile_state"] == "unlinked"
    assert payload["profile_epoch"]
    assert "PrivateAlias" not in response.get_data(as_text=True)
    assert "PrivateAlias" not in json.dumps(server._playback_event_signal(payload))


def test_receiver_outage_rotates_epoch_and_returns_only_opaque_context(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "RECEIVER_OUTAGE_GRACE_SECONDS", 0)
    old_epoch = server._observe_receiver_identity("PrivateAlias")["epoch"]

    def offline(*_args, **_kwargs):
        raise server.requests.RequestException("offline")

    monkeypatch.setattr(server._http, "get", offline)
    monkeypatch.setattr(
        server,
        "_read_legacy_state_file",
        lambda: (None, "/run/state", "state_file_missing"),
    )

    response = web.get("/api/now-playing")

    assert response.status_code == 503
    payload = response.get_json()
    assert payload["profile_state"] == "no_receiver"
    assert payload["profile_epoch"] != old_epoch
    assert response.headers["X-Spotify-Profile-State"] == "no_receiver"
    assert response.headers["X-Spotify-Profile-Epoch"] == payload["profile_epoch"]
    assert "PrivateAlias" not in response.get_data(as_text=True)

    signal = server._playback_event_signal(None, receiver_available=False)
    assert signal["receiver_available"] is False
    assert signal["profile_state"] == "no_receiver"
    assert signal["profile_epoch"] == payload["profile_epoch"]
    assert "PrivateAlias" not in json.dumps(signal)


def test_pairing_cookie_contains_only_opaque_epoch_not_receiver_identity(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("PrivateAlias")
    pairing = web.post("/api/auth/pairing").get_json()
    path = urlsplit(pairing["join_url"]).path
    assert re.fullmatch(r"/pair/[0-9A-HJKMNP-TV-Z]{12}", path)

    assert phone_get(web, path.lower()).status_code == 302
    with web.session_transaction(base_url="https://display.example") as browser_session:
        assert browser_session["oauth_pairing"]["profile_epoch"]
        serialised = json.dumps(dict(browser_session))
        assert "PrivateAlias" not in serialised
        assert "receiver_alias" not in serialised
        assert "account_id" not in serialised
        assert "display_name" not in serialised

    assert phone_get(web, "/login").status_code == 302
    with web.session_transaction(base_url="https://display.example") as browser_session:
        serialised = json.dumps(dict(browser_session))
        assert "PrivateAlias" not in serialised
        assert "receiver_alias" not in serialised
        assert "account_id" not in serialised
        assert "display_name" not in serialised


def test_oauth_handoff_during_provider_io_cannot_publish_old_profile(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post("/api/auth/pairing").get_json()
    assert phone_get(web, urlsplit(pairing["join_url"]).path).status_code == 302
    login = phone_get(web, "/login")
    state = parse_qs(urlsplit(login.location).query)["state"][0]
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": 3600,
        }),
    )
    status_calls = 0

    def provider_get(url, **_kwargs):
        nonlocal status_calls
        if url.endswith("/me"):
            return FakeResponse(payload={
                "id": "receiver-user",
                "account_id": "stable-account",
                "display_name": "Listener",
            })
        if url.endswith("/status"):
            status_calls += 1
            if status_calls == 2:
                server._observe_receiver_identity("other-user")
            return FakeResponse(payload=receiver_status("receiver-user"))
        raise AssertionError(url)

    monkeypatch.setattr(server._http, "get", provider_get)
    callback = phone_get(web, f"/callback?code=abc&state={state}")

    assert callback.status_code == 409
    assert callback.get_json()["code"] == "profile_changed"
    assert not json.loads(config_path.read_text()).get("spotify_profiles", {}).get("profiles")


def test_oauth_rechecks_epoch_after_waiting_for_token_lock(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    server._observe_receiver_identity("receiver-user")
    pairing = web.post("/api/auth/pairing").get_json()
    assert phone_get(web, urlsplit(pairing["join_url"]).path).status_code == 302
    login = phone_get(web, "/login")
    state = parse_qs(urlsplit(login.location).query)["state"][0]
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "refresh",
            "expires_in": 3600,
        }),
    )
    before_token_lock = threading.Event()
    lock_held = threading.Event()

    def provider_get(url, **_kwargs):
        if url.endswith("/me"):
            return FakeResponse(payload={
                "id": "receiver-user",
                "account_id": "stable-account",
                "display_name": "Listener",
            })
        if url.endswith("/status"):
            return FakeResponse(payload=receiver_status("receiver-user"))
        raise AssertionError(url)

    monkeypatch.setattr(server._http, "get", provider_get)
    original_binding_matches = server._receiver_binding_matches
    binding_checks = 0

    def binding_matches(binding, refresh=False):
        nonlocal binding_checks
        result = original_binding_matches(binding, refresh=refresh)
        binding_checks += 1
        if binding_checks == 2:
            before_token_lock.set()
        return result

    monkeypatch.setattr(server, "_receiver_binding_matches", binding_matches)

    def hold_token_lock_then_handoff():
        with server._user_token_lock:
            lock_held.set()
            assert before_token_lock.wait(2)
            server._observe_receiver_identity("other-user")

    holder = threading.Thread(target=hold_token_lock_then_handoff)
    holder.start()
    assert lock_held.wait(1)
    callback = phone_get(web, f"/callback?code=abc&state={state}")
    holder.join(2)

    assert callback.status_code == 409
    assert callback.get_json()["code"] == "profile_changed"
    assert not json.loads(config_path.read_text()).get("spotify_profiles", {}).get("profiles")


def test_stale_profile_epoch_makes_no_user_token_or_api_call(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a", token="refresh-a")
    old_epoch = server._observe_receiver_identity("alias-a")["epoch"]
    server._observe_receiver_identity("alias-b")
    calls = []
    monkeypatch.setattr(server._http, "post", lambda *_a, **_k: calls.append("post"))
    monkeypatch.setattr(server._http, "get", lambda *_a, **_k: calls.append("get"))

    assert server.fetch_user_playlists(
        account_id="account-a", profile_epoch=old_epoch
    ) == []
    assert calls == []


def test_deferred_a_build_is_discarded_after_a_to_b_to_a_handoff(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a", token="refresh-a")
    store_profile(config_path, account_id="account-b", alias="alias-b", token="refresh-b")
    context_a = server._receiver_context()
    server._observe_receiver_identity("alias-a")
    context_a = server._receiver_context()
    started = threading.Event()
    release = threading.Event()

    def delayed_build(account_id=None, profile_epoch=None):
        assert account_id == "account-a"
        assert profile_epoch == context_a["profile_epoch"]
        started.set()
        assert release.wait(2)
        return {"sections": [{"id": "private-a", "items": [{"id": "secret-a"}]}]}

    monkeypatch.setattr(server, "_build_crate_payload", delayed_build)
    server._rebuild_crate_async(context_a)
    assert started.wait(1)
    server._observe_receiver_identity("alias-b")
    server._observe_receiver_identity("alias-a")
    release.set()
    deadline = time.time() + 2
    while server._crate_building and time.time() < deadline:
        time.sleep(0.01)

    cache = server._crate_caches.get("profile:account-a")
    assert cache is None or cache["payload"] is None


def test_hot_a_cache_is_not_returned_after_handoff_during_lookup(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a")
    store_profile(config_path, account_id="account-b", alias="alias-b")
    server._observe_receiver_identity("alias-a")
    server._crate_caches["profile:account-a"] = {
        "built_at": time.time(),
        "payload": {"sections": [{"id": "private-a", "items": [{"id": "secret"}]}]},
    }
    original = server._crate_cache_for

    def handoff_after_cache_lookup(cache_key):
        cache = original(cache_key)
        server._observe_receiver_identity("alias-b")
        return cache

    monkeypatch.setattr(server, "_crate_cache_for", handoff_after_cache_lookup)

    payload = server.crate_payload()

    assert payload["profile_state"] == "linked"
    assert payload["sections"] == []
    assert payload["building"] is True
    assert "secret" not in json.dumps(payload)


def test_hot_private_crate_cache_is_not_returned_when_reauthorization_is_due(client):
    _web, config_path = client
    store_profile(config_path)
    server._observe_receiver_identity("receiver-user")
    linked = server._receiver_context()
    server._crate_caches[linked["cache_key"]] = {
        "built_at": time.time(),
        "payload": {
            "sections": [{"id": "yours", "items": [{"id": "secret-private"}]}]
        },
    }
    server._crate_cache.update({
        "built_at": time.time(),
        "payload": {
            "sections": [{"id": "house", "items": [{"id": "house-pick"}]}]
        },
    })

    mark_profile_reauth_due(config_path)
    payload = server.crate_payload()

    assert payload["profile_state"] == "reauth_required"
    assert [section["id"] for section in payload["sections"]] == ["house"]
    assert "secret-private" not in json.dumps(payload)


def test_second_cold_request_cannot_leak_first_build_after_reauthorization(
    client, monkeypatch
):
    _web, config_path = client
    store_profile(config_path)
    server._observe_receiver_identity("receiver-user")
    linked = server._receiver_context()
    first_saw_cold = threading.Event()
    release_first = threading.Event()

    class CoordinatedColdMiss:
        blocked = False

        def __bool__(self):
            if threading.current_thread().name == "cold-first" and not self.blocked:
                self.blocked = True
                first_saw_cold.set()
                assert release_first.wait(2)
            return False

    server._crate_caches[linked["cache_key"]] = {
        "built_at": 0,
        "payload": CoordinatedColdMiss(),
    }
    builds = []

    def build(account_id=None, profile_epoch=None):
        assert account_id == "account-stable"
        assert profile_epoch == linked["profile_epoch"]
        builds.append(threading.current_thread().name)
        return {
            "sections": [{"id": "yours", "items": [{"id": "secret-private"}]}]
        }

    monkeypatch.setattr(server, "_build_crate_payload", build)
    results = {}
    first = threading.Thread(
        name="cold-first",
        target=lambda: results.setdefault("first", server.crate_payload()),
    )
    second = threading.Thread(
        name="cold-second",
        target=lambda: results.setdefault("second", server.crate_payload()),
    )
    first.start()
    assert first_saw_cold.wait(1)
    second.start()
    second.join(2)
    assert second.is_alive() is False
    mark_profile_reauth_due(config_path)
    release_first.set()
    first.join(2)

    assert first.is_alive() is False
    assert builds == ["cold-second"]
    assert "secret-private" in json.dumps(results["second"])
    assert results["first"]["profile_state"] == "reauth_required"
    assert results["first"]["sections"] == []
    assert "secret-private" not in json.dumps(results["first"])


def test_private_crate_build_is_discarded_if_reauthorization_becomes_due(
    client, monkeypatch
):
    _web, config_path = client
    store_profile(config_path)
    server._observe_receiver_identity("receiver-user")
    linked = server._receiver_context()
    started = threading.Event()
    release = threading.Event()

    def delayed_build(account_id=None, profile_epoch=None):
        assert account_id == "account-stable"
        assert profile_epoch == linked["profile_epoch"]
        started.set()
        assert release.wait(2)
        return {
            "sections": [{"id": "yours", "items": [{"id": "secret-private"}]}]
        }

    monkeypatch.setattr(server, "_build_crate_payload", delayed_build)
    server._rebuild_crate_async(linked)
    assert started.wait(1)
    mark_profile_reauth_due(config_path)
    release.set()
    deadline = time.time() + 2
    while server._crate_building and time.time() < deadline:
        time.sleep(0.01)

    assert server._crate_building is False
    private_cache = server._crate_caches.get(linked["cache_key"])
    assert private_cache is None or private_cache["payload"] is None
    server._crate_cache.update({
        "built_at": time.time(),
        "payload": {
            "sections": [{"id": "house", "items": [{"id": "house-pick"}]}]
        },
    })
    payload = server.crate_payload()
    assert payload["profile_state"] == "reauth_required"
    assert [section["id"] for section in payload["sections"]] == ["house"]
    assert "secret-private" not in json.dumps(payload)


def test_invalid_grant_removes_only_affected_profile(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a", token="refresh-a")
    store_profile(config_path, account_id="account-b", alias="alias-b", token="refresh-b")
    epoch = server._observe_receiver_identity("alias-a")["epoch"]
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(
            status_code=400, payload={"error": "invalid_grant"}
        ),
    )

    assert server.get_user_token("account-a", profile_epoch=epoch) is None
    profiles = json.loads(config_path.read_text())["spotify_profiles"]["profiles"]
    assert "account-a" not in profiles
    assert profiles["account-b"]["refresh_token"] == "refresh-b"


def test_reauthorization_due_fails_closed_without_deleting_household_mapping(client, monkeypatch):
    web, config_path = client
    store_profile(config_path)
    mark_profile_reauth_due(config_path)
    server._observe_receiver_identity("receiver-user")
    monkeypatch.setattr(
        server._http, "post", lambda *_a, **_k: pytest.fail("must not refresh")
    )
    monkeypatch.setattr(
        server._http, "get", lambda *_a, **_k: pytest.fail("must not fetch user data")
    )

    context = server._receiver_context()
    assert context["profile_state"] == "reauth_required"
    assert context["account_id"] is None
    assert context["reauthorize_account_id"] == "account-stable"
    assert server.get_user_token("account-stable", context["profile_epoch"]) is None

    server._prune_expired_profiles()
    saved = json.loads(config_path.read_text())
    assert "account-stable" in saved["spotify_profiles"]["profiles"]
    assert server.profile_for_alias(
        server._profile_store(saved), "receiver-user"
    )["account_id"] == "account-stable"

    status = web.get("/api/auth/status").get_json()
    assert status["profile_state"] == "reauth_required"
    assert status["reauth_required"] is True
    assert status["session_kind"] == "household"
    assert status["profiles"][0]["reauth_required"] is True


def test_legacy_owner_with_unknown_authorization_time_remains_linked(client):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {"legacy-account": {
        "account_id": "legacy-account",
        "display_name": "Legacy",
        "refresh_token": "legacy-refresh",
        "kind": "owner",
        "connected_at": 1,
        "expires_at": None,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["legacy-alias"],
    }}}
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("legacy-alias")

    context = server._receiver_context()
    normalized = server._profile_by_id("legacy-account")
    assert context["profile_state"] == "linked"
    assert normalized["kind"] == "household"
    assert normalized["authorized_at"] is None
    assert normalized["reauthorize_at"] is None
    assert server._grant_reauthorization_due(normalized) is False


def test_reauthorizing_due_household_profile_replaces_grant_and_restores_link(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    store_profile(config_path, token="old-refresh")
    mark_profile_reauth_due(config_path)
    server._observe_receiver_identity("receiver-user")

    pairing = web.post("/api/auth/pairing").get_json()
    assert pairing["profile_kind"] == "household"
    assert phone_get(web, urlsplit(pairing["join_url"]).path).status_code == 302
    login = phone_get(web, "/login")
    state = parse_qs(urlsplit(login.location).query)["state"][0]
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_a, **_k: FakeResponse(payload={
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 3600,
        }),
    )
    monkeypatch.setattr(server._http, "get", spotify_get_for_identity())

    response = phone_get(web, f"/callback?code=abc&state={state}")
    assert response.status_code == 302
    saved = json.loads(config_path.read_text())
    profile = saved["spotify_profiles"]["profiles"]["account-stable"]
    assert profile["kind"] == "household"
    assert profile["refresh_token"] == "new-refresh"
    assert profile["authorized_at"] > time.time() - 5
    assert profile["reauthorize_at"] == server.reauthorization_deadline(
        profile["authorized_at"]
    )
    assert server._receiver_context()["profile_state"] == "linked"


def test_disconnect_removes_reauth_due_profile_and_revokes_inflight_callback(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    store_profile(config_path, token="old-refresh")
    mark_profile_reauth_due(config_path)
    old_epoch = server._observe_receiver_identity("receiver-user")["epoch"]

    pairing = web.post("/api/auth/pairing").get_json()
    assert phone_get(web, urlsplit(pairing["join_url"]).path).status_code == 302
    login = phone_get(web, "/login")
    state = parse_qs(urlsplit(login.location).query)["state"][0]

    # No account_id means "the selected profile", including reauth_required.
    disconnect = web.post("/api/auth/disconnect")
    assert disconnect.status_code == 204
    assert "account-stable" not in json.loads(
        config_path.read_text()
    )["spotify_profiles"]["profiles"]
    assert server._receiver_context()["profile_epoch"] != old_epoch
    assert server._receiver_context()["profile_state"] == "unlinked"

    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (True, None))
    monkeypatch.setattr(
        server._http, "post", lambda *_a, **_k: pytest.fail("must not exchange")
    )
    callback = phone_get(web, f"/callback?code=abc&state={state}")
    assert callback.status_code == 409
    assert callback.get_json()["code"] == "profile_changed"
    assert not json.loads(config_path.read_text())["spotify_profiles"]["profiles"]


def test_rotated_profile_token_is_saved_even_when_refresh_handoffs(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a", token="refresh-old")
    epoch = server._observe_receiver_identity("alias-a")["epoch"]

    def refresh(_refresh_token, _config):
        server._observe_receiver_identity("alias-b")
        return ({
            "access_token": "stale-access",
            "refresh_token": "refresh-rotated",
            "expires_in": 3600,
            "scope": "user-library-read",
        }, False)

    monkeypatch.setattr(server, "_refresh_token_response", refresh)

    assert server.get_user_token("account-a", profile_epoch=epoch) is None
    saved = json.loads(config_path.read_text())
    profile = saved["spotify_profiles"]["profiles"]["account-a"]
    assert profile["refresh_token"] == "refresh-rotated"
    assert "account-a" not in server._user_tokens


def test_legacy_rotation_is_preserved_when_alias_does_not_match(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config.update({
        "refresh_token": "legacy-old",
        "spotify_session": {"kind": "owner", "connected_at": 1, "expires_at": None},
    })
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("current-user")
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "legacy-rotated",
            "expires_in": 3600,
        }),
    )
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "id": "different-user",
            "account_id": "different-account",
            "display_name": "Different",
        }),
    )

    context = server._maybe_migrate_legacy_profile(server._receiver_context())

    saved = json.loads(config_path.read_text())
    assert context["profile_state"] == "unlinked"
    assert saved["refresh_token"] == "legacy-rotated"
    assert not saved.get("spotify_profiles", {}).get("profiles")


def test_exact_legacy_identity_migrates_atomically(client, monkeypatch):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config.update({
        "refresh_token": "legacy-old",
        "spotify_session": {"kind": "owner", "connected_at": 1, "expires_at": None},
    })
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("legacy-user")
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "access_token": "access",
            "refresh_token": "legacy-rotated",
            "expires_in": 3600,
            "scope": "user-library-read",
        }),
    )
    monkeypatch.setattr(
        server._http,
        "get",
        spotify_get_for_identity("legacy-user", "stable-legacy-account"),
    )

    context = server._maybe_migrate_legacy_profile(server._receiver_context())

    saved = json.loads(config_path.read_text())
    profile = saved["spotify_profiles"]["profiles"]["stable-legacy-account"]
    assert context["profile_state"] == "linked"
    assert profile["refresh_token"] == "legacy-rotated"
    assert profile["kind"] == "household"
    assert profile["authorized_at"] is None
    assert profile["reauthorize_at"] is None
    assert profile["receiver_aliases"] == ["legacy-user"]
    assert "refresh_token" not in saved
    assert "spotify_session" not in saved


def test_unlinked_receiver_gets_generic_crate_without_user_api_calls(client, monkeypatch):
    _web, _ = client
    monkeypatch.setattr(server, "load_vinyls", lambda *_args: [{
        "id": "fixture-album", "title": "Fixture Album",
        "uri": "spotify:album:fixture", "available": True,
    }])
    server._observe_receiver_identity("unlinked-user")
    monkeypatch.setattr(server, "load_idle_playlists", lambda: [{
        "id": "house", "title": "House", "uri": "spotify:playlist:house"
    }])
    monkeypatch.setattr(
        server._http,
        "post",
        lambda *_args, **_kwargs: pytest.fail("must not request a user token"),
    )
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: pytest.fail("must not call a private user API"),
    )

    payload = server.crate_payload()

    assert payload["profile_state"] == "unlinked"
    assert [section["id"] for section in payload["sections"]] == ["vinyls", "house"]


def test_idle_playlist_handoff_discards_private_payload_and_pairing_url(client, monkeypatch):
    web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a")
    store_profile(config_path, account_id="account-b", alias="alias-b")
    server._observe_receiver_identity("alias-a")
    calls = 0

    def launcher(include_private=True, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            server._observe_receiver_identity("alias-b")
            return {"title": "Your playlists", "playlists": [{
                "id": "private-a", "title": "Secret", "uri": "spotify:playlist:secret"
            }]}
        return {"title": "House picks", "playlists": []}

    monkeypatch.setattr(server, "idle_launcher_payload", launcher)

    response = web.get("/api/idle/playlists")
    payload = response.get_json()
    assert payload["playlists"] == []
    if payload["join_url"] is not None:
        assert server._kiosk_pairing["profile_epoch"] == payload["profile_epoch"]
    assert "secret" not in json.dumps(payload)


def test_pairing_route_rejects_receiver_change_before_response(client, monkeypatch):
    web, _ = client
    server._observe_receiver_identity("alias-a")

    def change_receiver(**_kwargs):
        server._observe_receiver_identity("alias-b")
        return "http://localhost/pair/0123456789AB"

    monkeypatch.setattr(server, "_new_pairing_url", change_receiver)
    response = web.post("/api/auth/pairing")
    assert response.status_code == 409
    assert response.get_json()["code"] == "profile_changed"


def test_receiver_context_is_read_only_while_crate_lock_is_held(client, monkeypatch):
    _web, _ = client
    monkeypatch.setattr(
        server,
        "_prune_expired_profiles",
        lambda *_a, **_k: pytest.fail("receiver context must not prune"),
    )
    with server._crate_build_lock:
        context = server._receiver_context()
    assert context["profile_state"] == "no_receiver"


def test_idle_receiver_falls_back_to_last_household_profile(client):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a")
    server._observe_receiver_identity(None, active=False)

    context = server._receiver_context()
    assert context["profile_state"] == "linked"
    assert context["account_id"] == "account-a"
    assert context["receiver_alias"] is None

    # An active but unknown listener still gets House picks only.
    server._observe_receiver_identity("stranger")
    context = server._receiver_context()
    assert context["profile_state"] == "unlinked"
    assert context["account_id"] is None


def test_idle_receiver_never_falls_back_to_guest_profiles(client):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    profiles = config.setdefault("spotify_profiles", {}).setdefault("profiles", {})
    profiles["guest-a"] = {
        "account_id": "guest-a",
        "display_name": "guest-a",
        "refresh_token": "refresh",
        "kind": "guest",
        "connected_at": time.time(),
        "expires_at": time.time() + 3600,
        "authorized_at": time.time(),
        "scopes": ["user-library-read"],
        "receiver_aliases": ["guest-alias"],
    }
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity(None, active=False)

    assert server._receiver_context()["profile_state"] == "no_receiver"


def test_top_tracks_are_deduplicated_to_rotation_albums(client, monkeypatch):
    _web, config_path = client
    store_profile(config_path, account_id="account-a", alias="alias-a")
    epoch = server._observe_receiver_identity("alias-a")["epoch"]
    monkeypatch.setattr(
        server,
        "get_user_token",
        lambda _account_id=None, profile_epoch=None: "access",
    )
    album = {
        "id": "album-1",
        "uri": "spotify:album:album-1",
        "name": "Rotation Album",
        "images": [{"url": "https://example.test/cover.jpg"}],
        "artists": [{"name": "Artist"}],
    }
    monkeypatch.setattr(
        server._http,
        "get",
        lambda *_args, **_kwargs: FakeResponse(payload={
            "items": [{"album": album}, {"album": dict(album)}]
        }),
    )

    items = server.fetch_top_albums(
        account_id="account-a", profile_epoch=epoch
    )

    assert len(items) == 1
    assert items[0]["uri"] == "spotify:album:album-1"


def test_oauth_scopes_are_library_only_unless_fallback_is_enabled(client):
    _web, _ = client
    default = server._oauth_scopes({})
    assert set(default) == {
        "user-read-private",
        "playlist-read-private",
        "playlist-read-collaborative",
        "user-library-read",
        "user-top-read",
    }
    assert not set(default).intersection(server.PLAYBACK_SCOPES)
    fallback = server._oauth_scopes({"allow_web_api_control_fallback": True})
    assert set(server.PLAYBACK_SCOPES).issubset(fallback)


def test_expired_guest_profiles_are_pruned_before_capacity_insert(client):
    _web, config_path = client
    config = json.loads(config_path.read_text())
    config["spotify_profiles"] = {"profiles": {}}
    for index in range(32):
        config["spotify_profiles"]["profiles"][f"expired-{index}"] = {
            "account_id": f"expired-{index}",
            "display_name": "Expired",
            "refresh_token": f"refresh-{index}",
            "kind": "guest",
            "connected_at": 1,
            "expires_at": time.time() - 1,
            "scopes": ["user-library-read"],
            "receiver_aliases": [f"old-alias-{index}"],
        }
    config_path.write_text(json.dumps(config))

    server._persist_profile_grant({
        "account_id": "new-account",
        "display_name": "New",
        "refresh_token": "new-refresh",
        "kind": "guest",
        "connected_at": time.time(),
        "expires_at": time.time() + 3600,
        "scopes": ["user-library-read"],
        "receiver_aliases": ["new-alias"],
    }, "new-alias")

    profiles = json.loads(config_path.read_text())["spotify_profiles"]["profiles"]
    assert list(profiles) == ["new-account"]


def test_wled_runtime_status_is_schema_checked_and_reports_liveness(client, monkeypatch, tmp_path):
    _web, _ = client
    status_file = tmp_path / "wled-status.json"
    status_file.write_text(json.dumps({
        "schema_version": 1,
        "updated_unix": time.time(),
        "enabled": True,
        "configured_devices": 1,
        "rendering": True,
        "spin_speed": 1.0,
        "udp_datagrams_queued": 123,
        "udp_local_send_errors": 2,
        "hosts_seen": ["192.168.24.67"],
        "playback": {
            "state": "active",
            "thread_alive": True,
            "consecutive_failures": 0,
            "last_success_age_seconds": 0.5,
        },
    }))
    monkeypatch.setattr(server, "WLED_STATUS_FILE", str(status_file))
    runtime = server._read_wled_runtime_status()
    assert runtime["ok"] is True
    assert runtime["playback"]["thread_alive"] is True
    assert runtime["udp_local_send_errors"] == 2


def test_wled_runtime_status_rejects_oversize_or_unknown_schema(client, monkeypatch, tmp_path):
    _web, _ = client
    status_file = tmp_path / "wled-status.json"
    status_file.write_bytes(b"x" * (64 * 1024 + 1))
    monkeypatch.setattr(server, "WLED_STATUS_FILE", str(status_file))
    assert server._read_wled_runtime_status()["reason"] == "invalid_size"
    status_file.write_text(json.dumps({"schema_version": 2, "updated_unix": time.time()}))
    assert server._read_wled_runtime_status()["reason"] == "unsupported_schema"


# ── Artist shelf: browse/play/queue the playing artist's other records ──


def _playing_state(track_id="t1", album_id="alb1", artist_id="art1"):
    return {
        "is_playing": True,
        "progress_ms": 1000,
        "item": {
            "id": track_id,
            "uri": f"spotify:track:{track_id}",
            "name": "Track",
            "artists": [{"name": "Artist", "id": artist_id}],
            "duration_ms": 200000,
            "album": {"id": album_id, "name": "Album", "images": []},
        },
    }


def _shelf_fixture(monkeypatch, albums=("alb2",)):
    monkeypatch.setattr(server, "read_playback_state", _playing_state)
    monkeypatch.setattr(server, "fetch_artist_albums", lambda _aid, _name="": [
        {"id": f"deep-{a}", "uri": f"spotify:album:{a}", "title": f"Album {a}",
         "subtitle": "Artist", "image": "", "accent": "#888", "type": "album"}
        for a in albums
    ])


def test_artist_albums_lists_other_records_by_playing_artist(client, monkeypatch):
    web, _ = client
    seen = {}

    def fake_fetch(artist_id, fallback_artist_name=""):
        seen["artist_id"] = artist_id
        return [
            {"id": "deep-alb1", "uri": "spotify:album:alb1", "title": "Playing",
             "subtitle": "Artist", "image": "", "accent": "#888", "type": "album"},
            {"id": "deep-alb2", "uri": "spotify:album:alb2", "title": "Other",
             "subtitle": "Artist", "image": "/img.jpg", "accent": "#888", "type": "album"},
        ]

    monkeypatch.setattr(server, "read_playback_state", _playing_state)
    monkeypatch.setattr(server, "fetch_artist_albums", fake_fetch)
    response = web.get("/api/artist/albums")
    assert response.status_code == 200
    data = response.get_json()
    assert seen["artist_id"] == "art1"
    assert data["artist"] == {"id": "art1", "name": "Artist"}
    # The record already on the platter is excluded from its own shelf.
    assert [a["album_id"] for a in data["albums"]] == ["alb2"]
    assert data["albums"][0]["uri"] == "spotify:album:alb2"
    assert data["albums"][0]["title"] == "Other"


def test_artist_albums_empty_when_nothing_playing(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "read_playback_state", lambda: None)
    monkeypatch.setattr(
        server, "fetch_artist_albums",
        lambda *_a, **_k: pytest.fail("must not fetch without a playing artist"),
    )
    response = web.get("/api/artist/albums")
    assert response.status_code == 200
    assert response.get_json() == {"artist": None, "albums": []}


def test_album_tracks_serves_shelf_albums_but_not_arbitrary(client, monkeypatch):
    web, _ = client
    _shelf_fixture(monkeypatch)
    monkeypatch.setattr(server, "lookup_album_tracks", lambda album_id: [
        {"number": 1, "disc": 1, "name": "T", "duration_ms": 1000,
         "uri": f"spotify:track:{album_id}-1"},
    ])
    on_shelf = web.get("/api/album/tracks?album_id=alb2")
    assert on_shelf.status_code == 200
    assert on_shelf.get_json()["tracks"][0]["uri"] == "spotify:track:alb2-1"
    assert web.get("/api/album/tracks?album_id=alb9").status_code == 409


def test_artist_play_scopes_to_shelf(client, monkeypatch):
    web, _ = client
    _shelf_fixture(monkeypatch)
    monkeypatch.setattr(server, "lookup_album_tracks", lambda album_id: [
        {"number": 1, "disc": 1, "name": "T", "duration_ms": 1000,
         "uri": f"spotify:track:{album_id}-1"},
    ])
    played = []
    monkeypatch.setattr(
        server, "play_uri_local",
        lambda uri, skip_to_uri=None: (played.append((uri, skip_to_uri)) or (True, "ok")),
    )

    whole = web.post("/api/artist/play", json={"uri": "spotify:album:alb2"})
    assert whole.status_code == 200
    from_track = web.post("/api/artist/play", json={
        "uri": "spotify:album:alb2", "skip_to_uri": "spotify:track:alb2-1",
    })
    assert from_track.status_code == 200
    assert played == [
        ("spotify:album:alb2", None),
        ("spotify:album:alb2", "spotify:track:alb2-1"),
    ]

    assert web.post("/api/artist/play", json={"uri": "spotify:album:alb9"}).status_code == 400
    assert web.post("/api/artist/play", json={
        "uri": "spotify:album:alb2", "skip_to_uri": "spotify:track:foreign",
    }).status_code == 400
    assert web.post("/api/artist/play", json={"uri": "spotify:playlist:x"}).status_code == 400
    assert len(played) == 2


def test_control_queue_expands_shelf_album_into_receiver_queue(client, monkeypatch):
    web, _ = client
    _shelf_fixture(monkeypatch)
    monkeypatch.setattr(server, "lookup_album_tracks", lambda album_id: [
        {"number": n, "disc": 1, "name": f"T{n}", "duration_ms": 1000,
         "uri": f"spotify:track:{album_id}-{n}"}
        for n in (1, 2, 3)
    ])
    posts = []

    def fake_post(url, json=None, timeout=None):
        posts.append((url, json))
        return FakeResponse(status_code=200)

    monkeypatch.setattr(server._http, "post", fake_post)
    response = web.post("/api/control/queue", json={"uri": "spotify:album:alb2"})
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "queued": 3, "of": 3}
    assert [p[1]["uri"] for p in posts] == [
        "spotify:track:alb2-1", "spotify:track:alb2-2", "spotify:track:alb2-3",
    ]
    assert all(p[0].endswith("/player/add_to_queue") for p in posts)


def test_control_queue_scopes_uris_and_degrades_when_receiver_is_down(client, monkeypatch):
    web, _ = client
    _shelf_fixture(monkeypatch)
    monkeypatch.setattr(server, "lookup_album_tracks", lambda album_id: [
        {"number": 1, "disc": 1, "name": "T", "duration_ms": 1000,
         "uri": f"spotify:track:{album_id}-1"},
    ])

    posts = []
    monkeypatch.setattr(
        server._http, "post",
        lambda url, json=None, timeout=None: (posts.append(json) or FakeResponse(status_code=200)),
    )
    # A track on the current album may be stacked; anything else may not.
    on_album = web.post("/api/control/queue", json={"uri": "spotify:track:alb1-1"})
    assert on_album.status_code == 200
    assert on_album.get_json()["queued"] == 1
    assert web.post("/api/control/queue", json={"uri": "spotify:track:foreign"}).status_code == 400
    assert web.post("/api/control/queue", json={"uri": "spotify:album:alb9"}).status_code == 400
    assert web.post("/api/control/queue", json={"uri": "spotify:playlist:x"}).status_code == 400
    assert len(posts) == 1

    def down(_url, json=None, timeout=None):
        raise server.requests.RequestException("receiver offline")

    monkeypatch.setattr(server._http, "post", down)
    outage = web.post("/api/control/queue", json={"uri": "spotify:album:alb2"})
    assert outage.status_code == 503


def _open_meteo(start, codes, *, sunrise=(), sunset=(), **columns):
    count = len(codes)
    defaults = {"is_day": 1, "temperature_2m": 12, "wind_speed_10m": 8, "wind_gusts_10m": 15, "wind_direction_10m": 225,
                "precipitation": 0, "precipitation_probability": 0, "cloud_cover": 50, "visibility": 20000}
    hourly = {"time": [start + hour * 3600 for hour in range(count)], "weather_code": codes}
    for name, default in defaults.items():
        hourly[name] = columns.get(name, [default] * count)
    return {"hourly": hourly, "daily": {"sunrise": list(sunrise), "sunset": list(sunset)}}


def test_weather_hours_return_the_next_24_measured_hours():
    now = 1_760_000_000
    start = now - 1800 - 3 * 3600  # three finished hours, one under way
    count = 40
    data = _open_meteo(
        start, [61] * count,
        is_day=[1] * 8 + [0] * 32,
        temperature_2m=[float(n) for n in range(count)],
        wind_gusts_10m=[42.5] * count,
        wind_direction_10m=[360.4] * count,
        precipitation=[2.345] * count,
        precipitation_probability=[150] * count,
        cloud_cover=[-5] * count,
        visibility=[None] * count,
        sunset=[start + 7 * 3600 + 900],
    )
    hours = server._weather_hours(data, now)
    assert len(hours) == 24
    assert hours[0] == {
        "from": start + 3 * 3600, "code": 61, "day": True, "temp": 3.0, "wind": 8.0, "gust": 42.5, "direction": 0,
        "rain": 2.35, "chance": 100, "cloud": 0, "visibility": None, "golden": None,
    }
    assert hours[4]["golden"] == "dusk" and hours[5]["day"] is False
    del data["hourly"]["visibility"]
    assert server._weather_hours(data, now)[0]["visibility"] is None, "visibility is optional"
    del data["hourly"]["wind_direction_10m"]
    assert server._weather_hours(data, now)[0]["direction"] is None, "direction is optional, never a false north"
    with pytest.raises(ValueError):
        server._weather_hours({"hourly": {"time": [now], "weather_code": []}}, now)
    with pytest.raises(ValueError):
        server._weather_hours(_open_meteo(start, [61]), now)


def test_weather_backdrop_caches_forecast_and_serves_stale_on_failure(client, monkeypatch):
    web, _ = client
    clock = [1_760_000_000.0]
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    calls = []
    responses = [FakeResponse(payload=_open_meteo(int(clock[0]) - 600, [61] * 48, precipitation=[1.2] * 48))]

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(server._http, "get", fake_get)
    first = web.get("/api/weather/backdrop").get_json()
    assert first["location"] == "Selby"
    assert first["stale"] is False
    assert len(first["hours"]) == 24
    assert first["hours"][0]["rain"] == 1.2 and first["hours"][0]["code"] == 61
    assert "precipitation" in calls[0][1]["params"]["hourly"]
    assert "wind_speed_10m" in calls[0][1]["params"]["hourly"]
    assert "wind_direction_10m" in calls[0][1]["params"]["hourly"]
    assert first["hours"][0]["direction"] == 225
    assert calls[0][0] == "https://api.open-meteo.com/v1/forecast"
    assert calls[0][1]["params"]["latitude"] == 53.7837
    assert calls[0][1]["params"]["longitude"] == -1.0672

    clock[0] += 10 * 60
    assert web.get("/api/weather/backdrop").status_code == 200
    assert len(calls) == 1, "a fresh forecast should not be fetched again"

    clock[0] += 30 * 60
    responses.append(server.requests.Timeout("slow"))
    stale = web.get("/api/weather/backdrop").get_json()
    assert stale["stale"] is True and stale["hours"]
    assert len(calls) == 2
    web.get("/api/weather/backdrop")
    assert len(calls) == 2, "a failed fetch should back off before retrying"

    clock[0] += 7 * 60 * 60
    responses.append(FakeResponse(status_code=500))
    assert web.get("/api/weather/backdrop").status_code == 503


def test_weather_backdrop_uses_configured_place_and_can_be_disabled(client, monkeypatch):
    web, _ = client
    config = server.load_config()
    config["weather"] = {"name": "York", "latitude": 53.959, "longitude": -1.0815}
    server.save_config(config)
    calls = []
    monkeypatch.setattr(server._http, "get", lambda url, **kwargs: calls.append(kwargs) or FakeResponse(
        payload=_open_meteo(int(server.time.time()) - 600, [0] * 48)))
    assert web.get("/api/weather/backdrop").get_json()["location"] == "York"
    assert calls[0]["params"]["latitude"] == 53.959

    config["weather"] = {"latitude": "north", "longitude": 999}
    assert server._normalize_config(config)["weather"] == {}
    config["weather"] = {"enabled": False}
    server.save_config(config)
    assert web.get("/api/weather/backdrop").status_code == 404
    assert len(calls) == 1
