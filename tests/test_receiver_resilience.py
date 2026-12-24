"""Slow receiver replies, ambiguous commands, listening history and phone errors."""

import json
import socket
import threading
import time

import pytest

import server
from test_server import (  # shared isolated-config fixture and helpers
    FakeResponse, client, enable_phone_pairing, phone_get, receiver_status, remote,
)

requests = server.requests


def add_profile(config_path, account_id, alias, connected_at=1.0, kind="household"):
    config = json.loads(config_path.read_text())
    config.setdefault("spotify_profiles", {}).setdefault("profiles", {})[account_id] = {
        "account_id": account_id, "display_name": account_id, "refresh_token": "refresh",
        "kind": kind, "connected_at": connected_at, "receiver_aliases": [alias],
        "expires_at": time.time() + 3600 if kind == "guest" else None,
    }
    config_path.write_text(json.dumps(config))


@pytest.fixture
def receiver(monkeypatch):
    """A scriptable /status plus a controllable monotonic clock."""
    box = {"reply": receiver_status("alice"), "now": 100.0}

    def get(url, **_kwargs):
        assert url.endswith("/status"), url
        if isinstance(box["reply"], Exception):
            raise box["reply"]
        if isinstance(box["reply"], FakeResponse):
            return box["reply"]
        return FakeResponse(payload=box["reply"])

    monkeypatch.setattr(server._http, "get", get)
    monkeypatch.setattr(server, "queue_track_enrichment", lambda _track_id: None)
    monkeypatch.setattr(server.time, "monotonic", lambda: box["now"])
    monkeypatch.setattr(server, "_read_legacy_state_file", lambda: (None, "/run/state", "state_file_missing"))
    return box


BAD_REPLIES = [
    requests.ReadTimeout("slow"),
    requests.ConnectionError("refused"),
    FakeResponse(status_code=500),
    FakeResponse(payload={"track": []}),
]


@pytest.mark.parametrize("bad", BAD_REPLIES)
def test_brief_receiver_failure_keeps_the_listener_and_epoch(client, receiver, bad):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    server.read_go_librespot_state()
    before = server._receiver_context()

    receiver["reply"] = bad
    assert server.read_go_librespot_state() == (False, None)
    receiver["now"] += server.RECEIVER_OUTAGE_GRACE_SECONDS - 0.1
    server.read_go_librespot_state()
    assert server._receiver_context() == before
    assert server._receiver_binding_matches({"profile_epoch": before["profile_epoch"]}, refresh=True)

    # A good reply restarts the clock, so separate stalls never add up.
    receiver["reply"] = receiver_status("alice")
    server.read_go_librespot_state()
    receiver["now"] += 60
    receiver["reply"] = bad
    server.read_go_librespot_state()
    assert server._receiver_context() == before


def test_slow_reply_never_shows_an_unlinked_guest_the_household_crate(client, receiver):
    web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    receiver["reply"] = receiver_status("visitor")
    epoch = web.get("/api/now-playing").get_json()["profile_epoch"]

    receiver["reply"] = requests.ReadTimeout("slow")
    stalled = web.get("/api/now-playing")

    assert stalled.status_code == 503
    assert stalled.get_json()["profile_state"] == "unlinked"
    assert stalled.get_json()["profile_epoch"] == epoch


def test_continuous_failure_becomes_an_outage(client, receiver):
    server._observe_receiver_identity("alice")
    epoch = server._receiver_context()["profile_epoch"]
    receiver["reply"] = requests.ReadTimeout("slow")
    for _ in range(server.RECEIVER_OUTAGE_GRACE_SECONDS + 1):
        server.read_go_librespot_state()
        receiver["now"] += 1
    context = server._receiver_context()
    assert context["profile_state"] == "no_receiver"
    assert context["profile_epoch"] != epoch
    assert not server._receiver_binding_matches({"profile_epoch": epoch})


@pytest.mark.parametrize("reply,state", [
    (FakeResponse(status_code=204), "no_receiver"),
    (receiver_status("visitor"), "unlinked"),
    ({"username": "visitor", "track": []}, "unlinked"),  # malformed, but names someone new
])
def test_definitive_change_takes_effect_during_the_grace(client, receiver, reply, state):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice", kind="guest")
    server.read_go_librespot_state()
    linked = server._receiver_context()
    assert linked["profile_state"] == "linked"
    receiver["reply"] = requests.ReadTimeout("slow")
    server.read_go_librespot_state()

    receiver["reply"] = reply
    server.read_go_librespot_state()

    context = server._receiver_context()
    assert context["profile_state"] == state
    assert context["account_id"] is None
    assert context["profile_epoch"] != linked["profile_epoch"]


def test_idle_shelf_prefers_the_last_household_listener(client, receiver):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice", connected_at=1)
    add_profile(config_path, "bob-account", "bob", connected_at=2)
    receiver["reply"] = FakeResponse(status_code=204)
    server.read_go_librespot_state()
    assert server._receiver_context()["account_id"] == "bob-account"  # newest link, nobody heard yet

    receiver["reply"] = receiver_status("alice")
    server.read_go_librespot_state()
    server._receiver_context()
    receiver["reply"] = FakeResponse(status_code=204)
    server.read_go_librespot_state()
    assert server._receiver_context()["account_id"] == "alice-account"

    server._disconnect_user_account("alice-account")
    assert server._receiver_context()["account_id"] == "bob-account"


# ── Commands the receiver never answered ─────────────────────

def test_play_against_a_receiver_that_answers_late_is_not_a_failure(client, monkeypatch):
    """Real sockets, so the actual requests/urllib3 exceptions are exercised."""
    listener = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(server, "GO_LIBRESPOT_API_BASE", f"http://127.0.0.1:{listener.getsockname()[1]}")
    real_post = server._http.post
    monkeypatch.setattr(server._http, "post", lambda url, **kw: real_post(url, **{**kw, "timeout": 0.2}))
    monkeypatch.setattr(server, "control_playback_web_api", lambda _a: pytest.fail("sent twice"))
    monkeypatch.setattr(server, "load_config", lambda: {"allow_web_api_control_fallback": True})

    assert server.play_uri_local("spotify:album:a") == (True, "unconfirmed")
    assert server.control_playback("next") == (True, "unconfirmed")
    assert server._queue_uri_local("spotify:track:a") == (False, server.QUEUE_UNCONFIRMED)

    # Accepted, then dropped without a reply: also unknown.
    dropper = threading.Thread(target=lambda: [listener.accept()[0].close() for _ in range(4)], daemon=True)
    dropper.start()
    assert server.play_uri_local("spotify:album:a") == (True, "unconfirmed")
    listener.close()


def test_refused_command_is_still_a_failure_and_may_use_the_fallback(client, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    monkeypatch.setattr(server, "GO_LIBRESPOT_API_BASE", f"http://127.0.0.1:{port}")
    ok, message = server.play_uri_local("spotify:album:a")
    assert not ok and "unavailable" in message
    sent = []
    monkeypatch.setattr(server, "load_config", lambda: {"allow_web_api_control_fallback": True})
    monkeypatch.setattr(server, "control_playback_web_api", lambda a: sent.append(a) or (True, "ok"))
    assert server.control_playback("next") == (True, "ok")
    assert sent == ["next"]


@pytest.mark.parametrize("path,body", [
    ("/api/control/next", None),
    ("/api/control/seek", {"position_ms": 5}),
    ("/api/control/volume", {"percent": 5}),
])
def test_unanswered_control_is_reported_as_unconfirmed(client, monkeypatch, path, body):
    web, _ = client

    def slow(*_a, **_k):
        raise requests.ReadTimeout("slow")

    monkeypatch.setattr(server._http, "get", slow)
    monkeypatch.setattr(server._http, "post", slow)
    response = web.post(path, json=body)
    assert response.status_code == 202
    assert response.get_json()["status"] == "unconfirmed"


def test_unconfirmed_queue_stops_and_reports_what_landed(client, monkeypatch):
    web, _ = client
    monkeypatch.setattr(server, "artist_shelf_albums", lambda: ("a", "A", [{"uri": "spotify:album:x"}]))
    monkeypatch.setattr(server, "lookup_album_tracks", lambda _a: [
        {"uri": f"spotify:track:{n}"} for n in range(4)])
    sent = []

    def queue(uri):
        sent.append(uri)
        return (True, "ok") if len(sent) < 3 else (False, server.QUEUE_UNCONFIRMED)

    monkeypatch.setattr(server, "_queue_uri_local", queue)
    response = web.post("/api/control/queue", json={"uri": "spotify:album:x"})
    assert response.status_code == 202
    assert response.get_json() == {
        "status": "unconfirmed", "queued": 2, "of": 4, "message": server.QUEUE_UNCONFIRMED}
    assert len(sent) == 3


# ── Buffering ────────────────────────────────────────────────

@pytest.mark.parametrize("paused,buffering,expected", [
    (False, True, (False, True)), (True, True, (False, False)), (False, False, (True, False)),
])
def test_buffering_is_distinct_from_paused(client, receiver, paused, buffering, expected):
    web, _ = client
    receiver["reply"] = {**receiver_status("alice"), "paused": paused, "buffering": buffering}
    payload = web.get("/api/now-playing").get_json()
    assert (payload["is_playing"], payload["is_buffering"]) == expected
    signal = server._playback_event_signal(payload)
    assert signal["is_buffering"] is expected[1]


# ── Listening history ────────────────────────────────────────

def play(receiver, alias, track, artist="artist-1", album=None):
    album = album or f"album-{track}"
    server._track_cache.set(track, {
        "id": track, "artists": [{"id": artist, "name": "Artist"}],
        "album": {"id": album, "name": album, "images": []},
    })
    status = receiver_status(alias)
    status["track"]["uri"] = f"spotify:track:{track}"
    receiver["reply"] = status
    server.read_go_librespot_state()
    epoch = server._receiver_identity_snapshot()["epoch"]
    _available, state = server.read_go_librespot_state()
    server._record_current_spin(state, epoch)


def uris(account_id):
    return [entry["uri"] for entry in server.recent_spin_items(account_id)]


def test_history_belongs_to_the_household_account_that_played_it(client, receiver, monkeypatch):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    add_profile(config_path, "bob-account", "bob")
    add_profile(config_path, "guest-account", "guest", kind="guest")
    play(receiver, "alice", "one")
    play(receiver, "alice", "two")
    play(receiver, "alice", "one")  # moves to the front, not duplicated
    play(receiver, "bob", "three")
    play(receiver, "guest", "four")
    play(receiver, "stranger", "five")

    assert uris("alice-account") == ["spotify:album:album-one", "spotify:album:album-two"]
    assert uris("bob-account") == ["spotify:album:album-three"]
    assert uris("guest-account") == uris("stranger") == uris(None) == []
    assert set(server._recent_spins["accounts"]) == {"alice-account", "bob-account"}


def test_spin_is_not_credited_across_a_handoff_or_from_the_fallback_source(client, receiver):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    add_profile(config_path, "bob-account", "bob")
    play(receiver, "alice", "one")
    epoch = server._receiver_identity_snapshot()["epoch"]
    _available, state = server.read_go_librespot_state()
    server._last_spin_key = None
    server._observe_receiver_identity("bob")
    server._record_current_spin(state, epoch)
    server._record_current_spin({**state, "source": {"event": "playing"}},
                                server._receiver_identity_snapshot()["epoch"])
    assert uris("bob-account") == []


def test_history_survives_restart_and_is_erased_on_disconnect(client, receiver):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    add_profile(config_path, "bob-account", "bob")
    play(receiver, "alice", "one")
    play(receiver, "bob", "two")
    server._flush_recent_spins()
    server._recent_spins = {"loaded": False, "accounts": {}}
    assert uris("alice-account") == ["spotify:album:album-one"]

    server._disconnect_user_account("alice-account")

    with open(server.RECENT_SPINS_FILE) as saved:
        assert set(json.load(saved)["accounts"]) == {"bob-account"}
    server.record_spin("alice-account", {}, {"album": {"id": "late"}})
    assert "alice-account" not in server._recent_spins["accounts"]


def test_steady_playback_does_no_repeat_work_or_writes(client, receiver, monkeypatch):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    for n in range(server.MAX_RECENT_SPINS + 5):
        play(receiver, "alice", f"t{n}")
    assert len(uris("alice-account")) == server.MAX_RECENT_SPINS
    server._flush_recent_spins()
    epoch = server._receiver_identity_snapshot()["epoch"]
    _available, state = server.read_go_librespot_state()
    monkeypatch.setattr(server, "load_config", lambda: pytest.fail("must return early"))
    server._record_current_spin(state, epoch)
    assert server._recent_spins_dirty is False


def test_crate_offers_recent_and_deeper_only_to_their_owner(client, receiver, monkeypatch):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    add_profile(config_path, "bob-account", "bob")
    play(receiver, "alice", "one")
    for name in ("fetch_user_playlists", "fetch_saved_albums", "fetch_top_albums"):
        monkeypatch.setattr(server, name, lambda **_k: [])
    monkeypatch.setattr(server, "load_idle_playlists", lambda: [{"uri": "spotify:playlist:house"}])
    monkeypatch.setattr(server, "load_vinyls", lambda _p: [])
    monkeypatch.setattr(server, "fetch_artist_albums", lambda artist: [
        {"uri": "spotify:album:album-one"}, {"uri": f"spotify:album:more-{artist}"}])

    payload = server._build_crate_payload("alice-account", server._receiver_context()["profile_epoch"])
    assert [(s["id"], s["title"]) for s in payload["sections"]] == [
        ("recent", "Recently spun"), ("deeper", "Deeper cuts"), ("house", "House picks")]
    recent, deeper = payload["sections"][0]["items"], payload["sections"][1]["items"]
    assert [item["uri"] for item in deeper] == ["spotify:album:more-artist-1"]
    assert "artist_ids" not in recent[0] and "ts" not in recent[0]
    assert all(s["id"] in server._CRATE_SECTION_ORDER for s in payload["sections"])

    for alias, account in (("bob", "bob-account"), ("stranger", None)):
        server._observe_receiver_identity(alias)
        payload = server._build_crate_payload(account, server._receiver_context()["profile_epoch"])
        assert [s["id"] for s in payload["sections"]] == ["house"]


@pytest.mark.parametrize("status,failed", [(503, True), (429, True), (403, False)])
def test_only_passing_faults_mark_deeper_cuts_as_failed(client, receiver, monkeypatch, status, failed):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    play(receiver, "alice", "one")
    monkeypatch.setattr(server, "get_client_token", lambda: "token")
    monkeypatch.setattr(server._http, "get", lambda *_a, **_k: FakeResponse(status_code=status))
    result = server.deeper_cut_items("alice-account")
    assert result == [] and isinstance(result, server._FailedFetch) is failed


@pytest.mark.parametrize("status,failed", [(None, True), (503, True), (401, False)])
def test_unreachable_sign_in_keeps_the_last_deeper_cuts(client, receiver, monkeypatch, status, failed):
    _web, config_path = client
    add_profile(config_path, "alice-account", "alice")
    play(receiver, "alice", "one")
    config = json.loads(config_path.read_text())
    config_path.write_text(json.dumps({**config, "client_id": "id", "client_secret": "secret"}))
    monkeypatch.setattr(server, "_client_token", None)
    monkeypatch.setattr(server, "_client_token_retry_at", 0.0)

    def post(*_args, **_kwargs):
        if status is None:
            raise server.requests.ConnectionError("offline")
        return FakeResponse(status_code=status)

    monkeypatch.setattr(server._http, "post", post)
    for _ in range(2):  # the second answer comes from the retry back-off
        assert isinstance(server.deeper_cut_items("alice-account"), server._FailedFetch) is failed


# ── Phone pages and owner sign-in ────────────────────────────

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def phone_html(web, path):
    return web.get(path, base_url="https://display.example", environ_base=remote(), headers=BROWSER)


@pytest.mark.parametrize("path,status,text", [
    ("/pair/ABCDEFGH1234", 400, "already been used"),
    ("/join?pair=nope", 400, "already been used"),
    ("/login", 401, "already been used"),
    ("/callback?error=access_denied", 400, "Nothing was linked"),
    ("/callback?error=%3Cscript%3Eboom", 400, "Spotify did not finish"),
    ("/callback?code=SECRETCODE&state=x", 400, "ran out of time"),
])
def test_phone_failures_are_pages_for_browsers_and_json_for_clients(client, path, status, text):
    web, config_path = client
    enable_phone_pairing(config_path)
    page = phone_html(web, path)
    body = page.get_data(as_text=True)
    assert page.status_code == status
    assert page.mimetype == "text/html" and page.headers["Cache-Control"] == "no-store"
    assert text in body
    assert "SECRETCODE" not in body and "boom" not in body and "/static/fonts.css" in body
    assert 'href="/"' not in body  # phones cannot reach the player through nginx
    plain = phone_get(web, path)
    assert plain.status_code == status and plain.is_json and plain.get_json()["error"]


def test_every_phone_message_code_has_copy_and_local_pages_lead_back(client):
    web, config_path = client
    for code in ("receiver_account_mismatch", "profile_changed", "alias_collision", "profile_limit"):
        assert code in server._PHONE_MESSAGES
    enable_phone_pairing(config_path)
    page = web.get("/callback?error=x", headers=BROWSER)
    assert page.status_code == 400
    assert "Phone linking needs attention" in page.get_data(as_text=True)
    assert 'href="/"' in page.get_data(as_text=True)


@pytest.mark.parametrize("kind", ["guest", "household"])
def test_join_page_matches_the_kind_of_link(client, kind):
    web, config_path = client
    enable_phone_pairing(config_path)
    config = json.loads(config_path.read_text())
    config["guest_session_hours"] = 6
    config_path.write_text(json.dumps(config))
    server._observe_receiver_identity("receiver-user")
    link = web.post("/api/auth/pairing", json={"profile_kind": kind}).get_json()["join_url"]
    assert phone_html(web, link.removeprefix("https://display.example")
                      if hasattr(str, "removeprefix") else link[len("https://display.example"):]).status_code == 302
    body = phone_html(web, "/join").get_data(as_text=True)
    assert ("6 hours after you sign in" in body) is (kind == "guest")
    assert ("household" in body.lower()) is (kind == "household")
    assert 'href="/login"' in body


def test_http_owner_login_explains_secure_cookies(client, monkeypatch):
    web, config_path = client
    enable_phone_pairing(config_path)
    monkeypatch.setitem(server.app.config, "SESSION_COOKIE_SECURE", True)

    def login(base_url):
        return web.post("/api/auth/owner", json={"token": "owner-secret"},
                        base_url=base_url, environ_base=remote())

    refused = login("http://pi5.local:5000")
    assert refused.status_code == 409
    assert "plain http" in refused.get_json()["error"]
    assert "Set-Cookie" not in refused.headers
    assert login("https://pi5.local").status_code == 200
    # nginx speaks http to Waitress but preserves the public Host.
    assert login("http://display.example").status_code == 200
    monkeypatch.setitem(server.app.config, "SESSION_COOKIE_SECURE", False)
    assert login("http://pi5.local:5000").status_code == 200
