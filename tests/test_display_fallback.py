import queue
import sys
import threading
import types


# The host audit runner does not install the optional graphical dependency;
# these polling-state tests never initialize or call pygame.
try:
    import pygame  # noqa: F401
except ModuleNotFoundError:
    _PYGAME_STUBBED = True
    sys.modules["pygame"] = types.ModuleType("pygame")
else:
    _PYGAME_STUBBED = False

import display

if _PYGAME_STUBBED:
    sys.modules.pop("pygame", None)


class _Response:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _one_poll(monkeypatch, response):
    player = display.SpotifyVinyl.__new__(display.SpotifyVinyl)
    player.running = True
    updates = []
    errors = []
    player._update_state = updates.append
    player._log_poll_error = errors.append

    def request(*_args, **_kwargs):
        player.running = False
        return response

    monkeypatch.setattr(display.requests, "get", request)
    monkeypatch.setattr(display.time, "sleep", lambda _seconds: None)
    player._poll_loop()
    return updates, errors


def test_pygame_fallback_preserves_state_on_malformed_success(monkeypatch):
    updates, errors = _one_poll(monkeypatch, _Response(200, ["wrong-shape"]))

    assert updates == []
    assert errors == ["now-playing response is not an active playback object"]


def test_pygame_fallback_treats_http_204_as_authoritative_idle(monkeypatch):
    updates, errors = _one_poll(monkeypatch, _Response(204))

    assert updates == [None]
    assert errors == []


def _art_player(monkeypatch):
    player = display.SpotifyVinyl.__new__(display.SpotifyVinyl)
    player.lock = threading.Lock()
    player._art_queue = queue.Queue(maxsize=1)
    player.is_playing, player.track_id = False, None
    player.art_surface, player.art_cache_url, player.art_requested_url = None, "", ""
    player.art_generation, player.art_failed_at, player._art_result = 0, 0.0, None
    fake = types.SimpleNamespace(image=types.SimpleNamespace(fromstring=lambda data, *_: data))
    monkeypatch.setattr(display, "pygame", fake)
    return player


def _show(player, track, art):
    player._update_state({"is_playing": True, "item": {
        "id": track, "album": {"images": [{"url": art}] if art else []},
    }})


def _download(player):
    generation, url = player._art_queue.get_nowait()
    if generation == player.art_generation and url == player.art_requested_url:
        player._art_result = (generation, url, url)
    player._consume_art_result()


def test_quick_skip_back_never_shows_the_other_tracks_cover(monkeypatch):
    player = _art_player(monkeypatch)
    _show(player, "a", "art-a")
    _download(player)
    assert player.art_surface == "art-a"

    _show(player, "b", "art-b")
    stale_b = player._art_queue.get_nowait()
    _show(player, "a", "art-a")
    player._art_result = (*stale_b, "art-b")
    player._consume_art_result()
    assert player.art_surface is None
    _download(player)
    assert player.art_surface == "art-a"


def test_cover_returns_after_a_track_without_artwork(monkeypatch):
    player = _art_player(monkeypatch)
    _show(player, "a", "art-a")
    _download(player)
    _show(player, "plain", "")
    assert player.art_surface is None
    _show(player, "a", "art-a")
    _download(player)
    assert player.art_surface == "art-a"


def test_tracks_on_one_album_share_a_single_download(monkeypatch):
    player = _art_player(monkeypatch)
    _show(player, "one", "album")
    _show(player, "two", "album")
    _download(player)
    assert player.art_surface == "album"
    _show(player, "three", "album")
    assert player.art_surface == "album" and player._art_queue.empty()
