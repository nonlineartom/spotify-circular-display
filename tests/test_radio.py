"""Interdimensional Radio: who may start it, and what happens to Spotify."""

import json
from pathlib import Path
import subprocess

import pytest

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
