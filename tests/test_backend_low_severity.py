"""Small backend fixes: one-use links, back-off, honest failures, bounded probes."""

import http.server
import json
import threading
import time
import urllib.parse

import pytest

import server
from test_receiver_resilience import add_profile
from test_server import (  # shared isolated-config fixture and helpers
    FakeResponse, client, enable_phone_pairing, phone_get, receiver_status, remote,
)

requests = server.requests


def pair_path(web, kind="household"):
    server._observe_receiver_identity("receiver-user")
    response = web.post(
        "/api/auth/pairing", json={"profile_kind": kind},
        headers={"X-Owner-Token": "owner-secret"}, base_url="http://127.0.0.1",
    )
    parts = urllib.parse.urlsplit(response.get_json()["join_url"])
    return parts.path + ("?" + parts.query if parts.query else "")


# Sign-in

def test_head_probe_does_not_spend_a_pairing_link(client):
    web, config_path = client
    enable_phone_pairing(config_path)
    path = pair_path(web)
    probe = web.head(path, base_url="https://display.example", environ_base=remote())
    assert probe.status_code == 405
    assert phone_get(web, path).status_code in (200, 302, 303)


@pytest.mark.parametrize("kind", ["household", "guest"])
def test_handover_scopes_are_requested_from_household_accounts_only(client, kind):
    web, config_path = client
    enable_phone_pairing(config_path)
    config = json.loads(config_path.read_text())
    config["spotify_handover"] = {"account_id": "owner"}
    config_path.write_text(json.dumps(config))
    phone_get(web, pair_path(web, kind))
    location = phone_get(web, "/login").headers["Location"]
    scope = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)["scope"][0]
    assert ("user-modify-playback-state" in scope) is (kind == "household")


def test_non_ascii_secrets_are_refused_not_a_server_error(client):
    web, _ = client
    local = {"base_url": "http://127.0.0.1"}
    assert web.post("/api/auth/owner", json={"token": "clé"}, **local).status_code in (401, 403)
    assert web.post("/api/auth/owner", json={"token": "\ud800"}, **local).status_code in (401, 403)
    assert web.get("/callback?code=x&state=%C3%A9", **local).status_code == 400
    assert web.post("/api/idle/play", json={"uri": "x", "profile_epoch": "é"}, **local).status_code == 409


def test_guest_success_page_says_access_is_temporary(client):
    web, _ = client
    html = web.get("/connect?auth=ok&kind=guest").get_data(as_text=True)
    assert "Guest access ends by itself" in html


# Config

def test_unchanged_config_is_not_rewritten(client, monkeypatch):
    writes = []
    real = server._atomic_write_json
    monkeypatch.setattr(server, "_atomic_write_json", lambda *a, **k: writes.append(a[0]) or real(*a, **k))
    server.update_config(lambda config: config.update(marker=1))
    server.update_config(lambda config: config.update(marker=1))
    assert len(writes) == 1
    server.update_config(lambda config: config.update(marker=2))
    assert len(writes) == 2
    assert server.load_config()["marker"] == 2


# Handover against a real config file

@pytest.fixture
def handover(client, monkeypatch):
    web, config_path = client
    add_profile(config_path, "owner", "owner-alias")
    config = json.loads(config_path.read_text())
    config["spotify_handover"] = {"account_id": "owner"}
    config["spotify_profiles"]["profiles"]["owner"]["scopes"] = list(server.PLAYBACK_SCOPES)
    config_path.write_text(json.dumps(config))
    box = {"alias": "owner-alias", "player": [], "puts": 0}

    def get(url, **_kwargs):
        if url.endswith("/status"):
            return FakeResponse(payload={**receiver_status(box["alias"]), "device_id": "pi"})
        assert url.endswith("/me/player"), url
        reply = box["player"].pop(0) if box["player"] else {"device": {"id": "pi"}, "is_playing": True}
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(payload=reply)

    def put(*_args, **_kwargs):
        box["puts"] += 1
        return FakeResponse(status_code=204)

    monkeypatch.setattr(server._http, "get", get)
    monkeypatch.setattr(server._http, "put", put)
    monkeypatch.setattr(server._http, "post", lambda *a, **k: FakeResponse(
        payload={"access_token": "access", "expires_in": 3600}))
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    box["transfer"] = lambda: web.post("/api/playback/transfer", base_url="http://127.0.0.1")
    return box


def test_handover_survives_a_dropped_confirmation_check(handover):
    handover["player"] = [requests.ReadTimeout("slow"), requests.ConnectionError("reset")]
    assert handover["transfer"]().status_code == 200
    assert handover["puts"] == 1


def test_handover_refuses_a_different_receiver_account(handover):
    handover["alias"] = "someone-else"
    assert handover["transfer"]().status_code == 409
    assert handover["puts"] == 0


def test_handover_refuses_an_account_without_playback_scopes(handover):
    server.update_config(lambda c: c["spotify_profiles"]["profiles"]["owner"].update(scopes=[]))
    assert handover["transfer"]().status_code >= 400
    assert handover["puts"] == 0


# Spotify lookups

def test_failed_app_token_is_not_retried_by_every_caller(client, monkeypatch):
    calls, clock = [], {"now": 100.0}

    def post(*_args, **_kwargs):
        calls.append(1)
        raise requests.ConnectTimeout("slow")

    monkeypatch.setattr(server.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(server._http, "post", post)
    assert [server.get_client_token() for _ in range(3)] == [None] * 3
    assert len(calls) == 1
    clock["now"] += server.CLIENT_TOKEN_RETRY_SECONDS + 1
    monkeypatch.setattr(server._http, "post", lambda *a, **k: FakeResponse(
        payload={"access_token": "app", "expires_in": 3600}))
    assert server.get_client_token() == "app"


def test_rate_limit_is_honoured_per_token(client, monkeypatch):
    sent = []

    def send(_self, request, **_kwargs):
        sent.append(request.headers["Authorization"])
        response = requests.Response()
        response.status_code = 429 if request.headers["Authorization"] == "Bearer a" else 200
        response.headers["Retry-After"] = "120"
        return response

    monkeypatch.setattr(server.HTTPAdapter, "send", send)
    adapter = server._http.get_adapter(f"{server.SPOTIFY_API_BASE}/me")

    def ask(token, method="GET"):
        request = requests.Request(
            method, f"{server.SPOTIFY_API_BASE}/me", headers={"Authorization": f"Bearer {token}"}).prepare()
        return adapter.send(request).status_code

    assert [ask("a"), ask("a"), ask("b")] == [429, 429, 200]
    assert sent == ["Bearer a", "Bearer b"]
    ask("a", "PUT")  # a listener's command is always attempted
    assert len(sent) == 3


@pytest.mark.parametrize("path, body", [
    ("/api/artist/play", {"uri": "spotify:album:shelf", "skip_to_uri": "spotify:track:one"}),
    ("/api/control/queue", {"uri": "spotify:album:shelf"}),
    ("/api/control/queue", {"uri": "spotify:track:one"}),
    ("/api/album/tracks", None),
])
def test_failed_track_lookup_is_unavailable_not_empty(client, monkeypatch, path, body):
    web, _ = client
    monkeypatch.setattr(server, "artist_shelf_albums", lambda: ("a", "A", [{"uri": "spotify:album:shelf"}]))
    monkeypatch.setattr(server, "current_album_id", lambda: "now")
    monkeypatch.setattr(server, "get_client_token", lambda: "app")
    monkeypatch.setattr(server._http, "get", lambda *a, **k: FakeResponse(status_code=500))
    response = web.post(path, json=body) if body else web.get(path)
    assert response.status_code == 503
    assert "Track list is unavailable" in response.get_json()["error"]


@pytest.mark.parametrize("uri, asked", [
    ("spotify:track:one", True), (None, True), ("spotify:episode:one", False), ("spotify:local:x", False),
])
def test_only_tracks_are_looked_up_in_the_catalogue(client, monkeypatch, uri, asked):
    queued = []
    monkeypatch.setattr(server, "queue_track_enrichment", queued.append)
    server.attach_album_extras({"item": {"id": "one", "uri": uri, "album": {}}})
    assert bool(queued) is asked


def test_missing_track_is_not_asked_for_again(client, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "get_client_token", lambda: "app")
    monkeypatch.setattr(server._http, "get", lambda *a, **k: calls.append(1) or FakeResponse(status_code=404))
    server.lookup_track("gone")
    server.lookup_track("gone")
    assert len(calls) == 1


@pytest.mark.parametrize("thumbnail, expected", [
    ("https://image-cdn-ak.spotifycdn.com/image/x", True),
    ("https://i.scdn.co/image/x", True),
    ("http://i.scdn.co/image/x", False),
    ("https://spotifycdn.com.evil.example/x", False),
    (["x"], False),
])
def test_house_covers_work_without_app_credentials(client, monkeypatch, thumbnail, expected):
    monkeypatch.setattr(server, "get_client_token", lambda: None)
    monkeypatch.setattr(server._http, "get", lambda *a, **k: FakeResponse(payload={"thumbnail_url": thumbnail}))
    assert bool(server.resolve_uri_image("spotify:playlist:abc")) is expected


# Playback commands

@pytest.mark.parametrize("path, body", [
    ("/api/control/seek", {"position_ms": 1000}), ("/api/control/volume", {"percent": 50}),
])
def test_no_session_is_reported_by_seek_and_volume(client, monkeypatch, path, body):
    web, _ = client
    monkeypatch.setattr(server._http, "get", lambda *a, **k: FakeResponse(payload=receiver_status()))
    monkeypatch.setattr(server._http, "post", lambda *a, **k: FakeResponse(status_code=204))
    assert web.post(path, json=body).status_code == 503


@pytest.fixture
def stack(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "artist_shelf_albums", lambda: ("a", "A", [{"uri": "spotify:album:shelf"}]))
    monkeypatch.setattr(server, "lookup_album_tracks", lambda _id: [
        {"uri": f"spotify:track:{n}"} for n in range(3)])
    return lambda: web.post("/api/control/queue", json={"uri": "spotify:album:shelf"})


def test_half_stacked_record_is_partial(stack, monkeypatch):
    replies = [(True, "ok"), (False, "Receiver error")]
    monkeypatch.setattr(server, "_queue_uri_local", lambda _uri: replies.pop(0))
    data = stack().get_json()
    assert (data["status"], data["queued"], data["of"]) == ("partial", 1, 3)


def test_stacking_stops_at_the_time_budget(stack, monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(server.time, "monotonic", lambda: clock["now"])

    def slow(_uri):
        clock["now"] += server.LIBRARY_QUEUE_BUDGET_SECONDS
        return True, "ok"

    monkeypatch.setattr(server, "_queue_uri_local", slow)
    data = stack().get_json()
    assert (data["status"], data["queued"]) == ("partial", 1)


def test_two_records_cannot_interleave(stack):
    with server._library_queue_lock:
        assert stack().status_code == 409
    assert not server._library_queue_lock.locked()


def test_slow_browse_command_blocks_disconnect_but_not_status(client, monkeypatch):
    web, _ = client
    uri = "spotify:album:abc"
    generation = {"context": server._receiver_context()}
    monkeypatch.setattr(server, "_library_request_context", lambda _epoch: generation["context"])
    monkeypatch.setattr(server, "_library_collection", lambda *_: ({"uri": uri}, generation))
    monkeypatch.setattr(server, "_library_account_changed", lambda _g: None)
    started, release, order = threading.Event(), threading.Event(), []

    def slow_play(_uri):
        started.set()
        assert release.wait(3)
        order.append("played")
        return True, "ok"

    monkeypatch.setattr(server, "play_uri_local", slow_play)
    monkeypatch.setattr(server, "_disconnect_user_account", lambda **_k: order.append("disconnected"))
    owner = {"headers": {"X-Owner-Token": "owner-secret"}, "base_url": "http://127.0.0.1"}
    play = threading.Thread(target=lambda: server.app.test_client().post(
        "/api/library/play", json={"uri": uri, "profile_epoch": "e"}, **owner))
    play.start()
    assert started.wait(2)

    def take_status_locks():
        with server._crate_build_lock, server._receiver_identity_lock:
            order.append("status")

    status = threading.Thread(target=take_status_locks)
    status.start()
    status.join(1)
    assert order == ["status"]
    leave = threading.Thread(target=lambda: server.app.test_client().post(
        "/api/auth/disconnect", **owner))
    leave.start()
    leave.join(0.2)
    assert order == ["status"]
    release.set()
    play.join(2)
    leave.join(2)
    assert order == ["status", "played", "disconnected"]


# Lyrics and weather

LYRICS = "/api/lyrics?track=Song&artist=Artist&album=Deluxe&duration=180"


@pytest.fixture
def song(client, monkeypatch):
    monkeypatch.setattr(server, "read_playback_state", lambda: {"item": {
        "id": "t", "name": "Song", "artists": [{"name": "Artist"}], "album": {"name": "Deluxe"}}})
    box = {"calls": [], "search": []}

    def get(url, **_kwargs):
        box["calls"].append(url)
        if url.endswith("/api/search"):
            if isinstance(box["search"], Exception):
                raise box["search"]
            return FakeResponse(payload=box["search"])
        return FakeResponse(status_code=404)

    monkeypatch.setattr(server._http, "get", get)
    box["ask"] = lambda: client[0].get(LYRICS)
    return box


def entry(**changes):
    return {"trackName": "Song", "artistName": "Artist", "duration": 181.0, "syncedLyrics": "[00:01]Hi", **changes}


def test_lyrics_come_from_another_edition_of_the_same_length(song):
    song["search"] = [entry(duration=240, syncedLyrics="[00:01]Live"), entry()]
    assert song["ask"]().get_json()["syncedLyrics"] == "[00:01]Hi"


@pytest.mark.parametrize("wrong", [
    {"duration": 190}, {"trackName": "Song (Live)"}, {"artistName": "Someone"}, {"syncedLyrics": None},
])
def test_other_versions_are_not_used_and_the_miss_is_cached(song, wrong):
    song["search"] = [entry(**wrong)]
    assert song["ask"]().get_json()["status"] == "not_found"
    assert song["ask"]().get_json()["cached"] is True
    assert len(song["calls"]) == 2


def test_failed_lyrics_lookup_is_an_error_not_a_miss(song):
    song["search"] = requests.ReadTimeout("slow")
    response = song["ask"]()
    assert response.status_code == 503 and int(response.headers["Retry-After"]) > 0
    song["search"] = [entry()]
    assert song["ask"]().status_code == 200


@pytest.mark.parametrize("weather, expected", [
    ({"latitude": 1.0, "longitude": 2.0}, (None, 1.0, 2.0)),
    ({"name": "York", "latitude": 1.0, "longitude": 2.0}, ("York", 1.0, 2.0)),
    ({"name": "York", "latitude": 1.0}, tuple(server.WEATHER_DEFAULT.values())),
    ({}, tuple(server.WEATHER_DEFAULT.values())),
])
def test_weather_place_is_never_half_default(weather, expected):
    settings = server._weather_settings({"weather": weather})
    assert (settings.get("name"), settings["latitude"], settings["longitude"]) == expected


# Light discovery

@pytest.fixture
def lan_device():
    class Device(http.server.BaseHTTPRequestHandler):
        info = json.dumps({"name": "Lamp", "brand": "WLED", "product": "FOSS", "ver": "0.15", "vid": 2400000,
                           "mac": "aabbccddeeff", "leds": {"count": 46}}).encode()
        mode = "good"
        hits = []

        def do_GET(self):
            self.hits.append(self.path)
            if self.mode == "redirect" and self.path == "/json/info":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            try:
                if self.mode == "huge":
                    self.wfile.write(b" " * (server.MAX_WLED_INFO_BYTES + 10))
                while self.mode == "drip":
                    self.wfile.write(b" ")
                    time.sleep(0.05)
                self.wfile.write(self.info)
            except OSError:
                pass

        def log_message(self, *_args):
            pass

    Device.hits = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Device)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Device, f"127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_probe_reads_a_real_light(lan_device):
    assert server._probe_wled(lan_device[1])[3] == 46


@pytest.mark.parametrize("mode", ["redirect", "huge", "drip"])
def test_probe_gives_up_on_odd_devices(lan_device, monkeypatch, mode):
    device, host = lan_device
    device.mode = mode
    monkeypatch.setattr(server, "WLED_PROBE_TOTAL_SECONDS", 0.3)
    started = time.monotonic()
    assert server._probe_wled(host) is None
    assert time.monotonic() - started < 2
    assert device.hits == ["/json/info"]


@pytest.mark.parametrize("query, lights, scans", [
    ("?routine=1", True, 0), ("?routine=1", False, 1), ("", True, 1),
])
def test_routine_checks_do_not_sweep_once_lights_are_set_up(client, monkeypatch, query, lights, scans):
    web, _ = client
    if lights:
        server.update_config(lambda c: c.update(wled={"enabled": True, "devices": [{"host": "192.168.1.9"}]}))
    calls = []
    monkeypatch.setattr(server, "_request_wled_scan", lambda: calls.append(1))
    response = web.get("/api/wled/discovered" + query, headers={"X-Owner-Token": "owner-secret"},
                       base_url="http://127.0.0.1")
    assert response.status_code == 200
    assert len(calls) == scans
