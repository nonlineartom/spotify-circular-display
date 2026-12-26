"""Regression checks for the circular player review. No hardware or network."""
import importlib
import sys
import types

import pytest

import server
from test_server import FakeResponse, client


@pytest.fixture
def controls(monkeypatch):
    monkeypatch.setitem(sys.modules, "RPi", types.ModuleType("RPi"))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", types.ModuleType("GPIO"))
    monkeypatch.setenv("GPIO_VOLUME_STEP", "5")
    monkeypatch.delitem(sys.modules, "gpio_buttons", raising=False)
    try:
        yield importlib.import_module("gpio_buttons")
    finally:
        sys.modules.pop("gpio_buttons", None)


def test_gpio_reads_current_receiver_volume_each_time(controls, monkeypatch):
    posts = []
    levels = iter([20, 97, 0])

    def fake(method, path, payload=None):
        if method == "GET" and path == "/api/now-playing":
            return FakeResponse(200, {"device": {"volume_percent": next(levels)}})
        assert (method, path) == ("POST", "/api/control/volume")
        posts.append(payload["percent"])

    monkeypatch.setattr(controls, "_request", fake)
    controls._perform("volume_down")
    controls._perform("volume_up")
    controls._perform("volume_down")
    assert posts == [15, 100, 0]


@pytest.mark.parametrize("status, data", [
    (204, {}), (200, {}), (200, {"device": {"volume_percent": False}}),
    (200, {"device": {"volume_percent": 120}}),
])
def test_gpio_does_not_guess_a_volume(controls, monkeypatch, status, data):
    def fake(method, path, payload=None):
        assert method == "GET"
        return FakeResponse(status, data)

    monkeypatch.setattr(controls, "_request", fake)
    with pytest.raises(RuntimeError):
        controls._perform("volume_down")


@pytest.mark.parametrize("handoff", ["prior", "lookup", "append"])
def test_public_album_queue_stops_on_handoff(client, monkeypatch, handoff):
    web, _ = client
    sent = []
    server._observe_receiver_identity("first")
    epoch = server._receiver_identity_snapshot()["epoch"]

    def lookup(_):
        if handoff == "lookup":
            server._observe_receiver_identity("second")
        return [{"uri": f"spotify:track:{n}"} for n in (1, 2, 3)]

    def append(uri):
        sent.append(uri)
        server._observe_receiver_identity("second")
        return True, "ok"

    monkeypatch.setattr(server, "artist_shelf_albums", lambda: ("a", "A", [{"uri": "spotify:album:shelf"}]))
    monkeypatch.setattr(server, "lookup_album_tracks", lookup)
    monkeypatch.setattr(server, "_queue_uri_local", append)
    if handoff == "prior":
        server._observe_receiver_identity("second")
    res = web.post("/api/control/queue", json={"uri": "spotify:album:shelf", "profile_epoch": epoch})
    assert res.status_code == 409 and res.json["code"] == "profile_changed"
    assert len(sent) == (1 if handoff == "append" else 0)
    assert not server._library_queue_lock.locked()


def test_touch_steps_agree_with_backlight(client):
    web, _ = client
    html = web.get("/").get_data(as_text=True)
    for name, step in (("brightness", 10), ("volume", 5)):
        for delta in (-step, step):
            assert f'data-level="{name}" data-step="{delta}"' in html
    assert 'id="controls-brightness" step="10"' in html
