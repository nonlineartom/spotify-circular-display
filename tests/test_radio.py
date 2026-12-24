"""Interdimensional Radio: who may start it, and what happens to Spotify."""

import base64
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from scripts import radio_feedback
import server

ROOT = Path(__file__).resolve().parents[1]
PLAYLIST = "https://suno.com/playlist/00000000-0000-4000-8000-000000000000"


@pytest.fixture
def radio(monkeypatch):
    calls = {"player": [], "units": [], "playing": True, "url": PLAYLIST}
    monkeypatch.setattr(server.app, "testing", True)
    monkeypatch.setattr(server, "load_config", lambda: {"radio": {"playlist_url": calls["url"]}})
    monkeypatch.setattr(server, "read_playback_state_with_availability",
                        lambda: ({"is_playing": calls["playing"]}, True))
    monkeypatch.setattr(server, "_player_command", lambda name: calls["player"].append(name) or True)
    monkeypatch.setattr(server, "_sound_device_is_free", lambda: True)
    monkeypatch.setattr(server.subprocess, "run", lambda command, **_kw: calls["units"].append(command))
    monkeypatch.setattr(server, "_rate_limit", lambda *_args: True)

    class Inline:
        def __init__(self, target, daemon):
            self.start = target

    monkeypatch.setattr(server.threading, "Thread", Inline)
    server._radio_interrupted_spotify.clear()
    yield calls
    server._radio_interrupted_spotify.clear()


def test_start_pauses_spotify_and_closing_resumes_it(radio):
    client = server.app.test_client()
    assert client.post("/api/radio/start").status_code == 202
    assert radio["player"] == ["pause"]
    assert radio["units"][0][-1] == "spotify-radio.service"

    radio["playing"] = False
    assert client.post("/api/radio/finished").status_code == 200
    assert client.post("/api/radio/finished").status_code == 200
    assert radio["player"] == ["pause", "resume"]


def test_spotify_that_was_already_paused_stays_paused(radio):
    radio["playing"] = False
    client = server.app.test_client()
    client.post("/api/radio/start")
    client.post("/api/radio/finished")
    assert radio["player"] == []


def test_failed_start_gives_spotify_back(radio, monkeypatch):
    def fail(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, "systemctl")

    monkeypatch.setattr(server.subprocess, "run", fail)
    client = server.app.test_client()
    assert client.post("/api/radio/start").status_code == 503
    assert radio["player"] == ["pause", "resume"]
    client.post("/api/radio/finished")
    assert radio["player"] == ["pause", "resume"]


@pytest.mark.parametrize("path", ["/api/radio/start", "/api/radio/finished"])
def test_only_the_display_itself_may_switch(radio, path):
    client = server.app.test_client()
    assert client.post(path, headers={"X-Forwarded-For": "192.168.1.9"}).status_code == 403
    assert client.post(path, environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403
    assert radio["units"] == radio["player"] == []


@pytest.mark.parametrize("url", [None, "", 7, "http://suno.com/playlist/x", "https://example.com/" + "a" * 36,
                                 PLAYLIST + "\nx"])
def test_the_button_and_start_need_a_suno_playlist(radio, url):
    client = server.app.test_client()
    assert b'id="controls-radio"' in client.get("/").data
    radio["url"] = url
    assert b'id="controls-radio"' not in client.get("/").data
    assert client.post("/api/radio/start").status_code == 409


def test_a_playlist_chosen_on_the_radio_is_kept(radio, monkeypatch):
    saved = {"wled": {"enabled": True}}
    monkeypatch.setattr(server, "update_config", lambda change: change(saved))
    client = server.app.test_client()
    path, body = "/api/radio/playlist", {"playlist_url": PLAYLIST}
    extension = {"Origin": server.RADIO_EXTENSION_ORIGIN, "Sec-Fetch-Site": "cross-site"}
    assert client.post(path, json=body, headers=extension).status_code == 200
    assert saved == {"wled": {"enabled": True}, "radio": {"playlist_url": PLAYLIST}}

    saved.clear()
    for origin in ("https://suno.com", "chrome-extension://" + "a" * 32, "null"):
        assert client.post(path, json=body, headers={"Origin": origin}).status_code == 403
    assert client.post(path, json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/api/radio/start", headers=extension).status_code == 403
    assert client.post(path, json=body, environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403
    for wrong in ({}, [], {"playlist_url": 7}, {"playlist_url": PLAYLIST + "?new"}, {"playlist_url": "https://example.com/"}):
        assert client.post(path, json=wrong).status_code == 400
    assert saved == {}


def test_ratings_are_kept_changed_and_taken_back(radio, monkeypatch, tmp_path):
    path = tmp_path / "ratings.json"
    monkeypatch.setattr(server, "RADIO_RATINGS_FILE", str(path))
    client = server.app.test_client()
    extension = {"Origin": server.RADIO_EXTENSION_ORIGIN, "Sec-Fetch-Site": "cross-site"}
    song, other = "0" * 8 + "-0000-4000-8000-" + "0" * 12, "1" * 8 + "-0000-4000-8000-" + "0" * 12

    def rate(rating, song=song, **options):
        body = {"song": song, "title": "Tinsel", "rating": rating}
        return client.post("/api/radio/ratings", json=body, **{"headers": extension, **options}).status_code

    assert client.get("/api/radio/ratings").json == {}
    assert rate("love") == rate("ehhh", other) == rate("ehhh") == 200
    assert client.get("/api/radio/ratings").json == {song: "ehhh", other: "ehhh"}
    assert json.loads(path.read_text())[song]["title"] == "Tinsel"
    assert rate(None) == 200
    assert client.get("/api/radio/ratings").json == {other: "ehhh"}

    kept = path.read_text()
    assert rate("love", headers={"Origin": "https://suno.com"}) == 403
    assert rate("love", environ_base={"REMOTE_ADDR": "192.168.1.9"}) == 403
    assert client.get("/api/radio/ratings", environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403
    assert rate("great") == rate("love", "../x") == rate("love", 7) == rate([]) == 400
    assert path.read_text() == kept

    path.write_text("{damaged")
    monkeypatch.setattr(server.app, "testing", False)
    monkeypatch.setitem(server.app.config, "PROPAGATE_EXCEPTIONS", False)
    assert rate("love") == 500
    assert path.read_text() == "{damaged"


def test_feedback_brief_sets_loved_styles_against_the_rest(monkeypatch, tmp_path, capsys):
    path = tmp_path / "ratings.json"
    path.write_text(json.dumps({"a": {"title": "Tinsel", "rating": "love"}, "b": {"title": "Slush", "rating": "ehhh"},
                                "c": {"title": "Gone", "rating": "love"}}))
    clips = {"a": {"metadata": {"tags": "Brass band, waltz", "negative_tags": "country", "prompt": "Tinsel lyric"}},
             "b": {"metadata": {"tags": "brass band, synth", "prompt": "Slush lyric"}}, "c": None}
    monkeypatch.setattr(radio_feedback, "clip", clips.get)
    radio_feedback.main(str(path))
    brief = capsys.readouterr().out
    assert "2 loved, 1 ehhh" in brief
    assert "| brass band | 1 | 1 |" in brief and "| waltz | 1 | 0 |" in brief and "| synth | 0 | 1 |" in brief
    assert brief.index("Tinsel lyric") < brief.index("## Ehhh") < brief.index("Slush lyric")
    assert "Suno no longer has this song" in brief


def test_the_server_trusts_exactly_the_shipped_extension():
    key = json.loads((ROOT / "radio/manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    identifier = "".join(chr(ord("a") + int(digit, 16)) for digit in digest)
    assert server.RADIO_EXTENSION_ORIGIN == f"chrome-extension://{identifier}"


def test_radio_service_always_hands_the_screen_back():
    unit = (ROOT / "services/spotify-radio.service").read_text()
    assert "Conflicts=spotify-kiosk.service" in unit
    assert "After=spotify-kiosk.service" in unit
    assert 'ExecStopPost="@PROJECT_DIR@/display-launch.sh" radio-finished' in unit
    assert "[Install]" not in unit  # a reboot always returns to Spotify
    assert "Restart=" not in unit


def test_every_page_in_the_radio_browser_has_an_exit():
    manifest = json.loads((ROOT / "radio/manifest.json").read_text())
    assert manifest["content_scripts"][0]["matches"] == ["https://*/*"]
    source = (ROOT / "radio/radio.js").read_text()
    exit_button = source.index('$("exit").addEventListener')
    assert exit_button < source.index("if (extensionPage) {") < source.index("if (!onAir) {")
