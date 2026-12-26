"""Exercise the owner boundary, asynchronous checks and the already-open collection."""

import json
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace

import pytest
import requests
from test_library_owner import library_client  # noqa: F401

import server
import vinyl_covers
import vinyl_library as library

STATUS = "/api/vinyls/covers"
REFRESH = STATUS + "/refresh"
BODY = {"profile_epoch": "library-epoch"}
REMOTE = {"REMOTE_ADDR": "192.168.1.50"}
IMG = "https://i.scdn.co/image/"
ALBUMS = [
    {
        "uri": "spotify:album:" + k * 22,
        "image": IMG + k,
        "title": "Pressing " + k,
        "subtitle": "Artist",
        "edition_note": "Private copy",
        "availability": available,
    }
    for k, available in [("a", "available"), ("b", "unavailable")]
]


def response(album_id, status=200):
    return SimpleNamespace(
        status_code=status,
        headers={"Retry-After": "70"},
        json=lambda: {
            "id": album_id,
            "images": [
                {"height": 640, "width": 640, "url": IMG + album_id[0]},
                {"height": 300, "width": 300, "url": IMG + "grid" + album_id[0]},
            ],
        },
    )


@pytest.fixture
def covers(request, tmp_path, monkeypatch):
    web, _ = request.getfixturevalue("library_client")
    path = tmp_path / "collection.json"
    raw = json.dumps({"albums": ALBUMS, "note": "Never replace me"}).encode()
    path.write_bytes(raw)
    pauses, calls = [], []
    job = vinyl_covers.CoverRefresh(server, pause=pauses.append)
    monkeypatch.setattr(server, "VINYLS_FILE", str(path))
    monkeypatch.setattr(server, "_vinyl_covers", job)
    monkeypatch.setattr(server, "_rate_buckets", OrderedDict())
    monkeypatch.setattr(server, "get_client_token", lambda: "test-app-token")
    monkeypatch.setattr(server, "_album_response", lambda aid, token: calls.append(aid) or response(aid))
    items = library.load_vinyls(path)
    server._crate_cache["payload"]["sections"].insert(0, {"id": "vinyls", "items": items})
    return SimpleNamespace(web=web, path=path, raw=raw, job=job, calls=calls, pauses=pauses, cached=items)


def done(c):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        status = c.web.get(STATUS)
        assert status.status_code == 200
        data = status.get_json()
        if not data["running"]:
            return data
        time.sleep(0.005)
    pytest.fail("cover check failed to finish")


def test_owner_epoch_origin_and_input_required(covers):
    c = covers
    assert c.web.get(STATUS, environ_base=REMOTE).status_code == 401
    assert c.web.post(REFRESH, json=BODY, environ_base=REMOTE).status_code == 401
    assert c.web.post(REFRESH, json=BODY, headers={"Origin": "https://elsewhere.test"}).status_code == 403
    assert c.web.post(REFRESH, json=[]).status_code == 400
    assert c.web.post(REFRESH, json={"profile_epoch": "expired"}).status_code == 409
    assert c.web.post(REFRESH, json={}).status_code == 409
    assert not c.calls and c.path.read_bytes() == c.raw


def test_coverage_is_private_and_refresh_updates_a_cached_crate(covers, monkeypatch):
    c = covers
    initial = c.web.get(STATUS)
    assert initial.headers["Cache-Control"] == "no-store"
    assert initial.get_json()["ready"] == 0 and not c.calls
    assert (
        c.web.post(REFRESH, json=dict(BODY, uri="spotify:album:" + "x" * 22, image=IMG + "x")).status_code
        == 202
    )
    data = done(c)
    assert data["ready"] == data["total"] == data["checked"] == data["saved"] == 2
    assert data["expires_at"] > time.time() + 6 * 86400
    assert "spotify:album" not in str(data) and "Artist" not in str(data) and IMG not in str(data)
    assert c.calls == ["a" * 22, "b" * 22] and c.pauses == [2]
    assert c.web.post(REFRESH, json=BODY).status_code == 200
    assert len(c.calls) == 2 and c.job.revision == 1
    assert c.path.read_bytes() == c.raw
    # Reuse a cached profile built before the check, without fetching any metadata.
    monkeypatch.setattr(server, "get_client_token", lambda: pytest.fail("must stay local"))
    crate = c.web.get("/api/crate")
    assert crate.headers["X-Vinyl-Grid"] == "1"
    rows = crate.get_json()["sections"][0]["items"]
    assert [r["grid_image"] for r in rows] == [IMG + "grida", IMG + "gridb"]
    assert rows[0]["image"] == IMG + "a" and not rows[1]["playable"]
    assert all("grid_image" not in item for item in c.cached)
    monkeypatch.setattr(server, "read_playback_state_with_availability", lambda: (None, True))
    assert c.web.get("/api/now-playing").headers["X-Vinyl-Grid"] == "1"
    assert "X-Vinyl-Grid" not in c.web.get("/api/now-playing", environ_base=REMOTE).headers


def test_refresh_deduplicates_while_settings_is_closed_and_reopened(covers, monkeypatch):
    c = covers
    pause = threading.Event()
    entered = threading.Event()

    def wait(seconds):
        entered.set()
        pause.wait(3)

    monkeypatch.setattr(c.job, "pause", wait)
    try:
        assert c.web.post(REFRESH, json=BODY).status_code == 202
        assert entered.wait(1)
        state = c.web.get(STATUS).get_json()
        assert state["running"] and state["checked"] == 1 and state["planned"] == 2
        assert c.web.post(REFRESH, json=BODY).get_json() == state
        assert len(c.calls) == 1
        changed = [dict(ALBUMS[0], image=IMG + "other"), ALBUMS[1]]
        c.path.write_text(json.dumps({"albums": changed}))
    finally:
        pause.set()
    state = done(c)
    assert len(c.calls) == 2 and state["ready"] == state["saved"] == 1
    assert "grid_image" not in library.load_vinyls(c.path)[0]
    assert json.loads(c.path.read_text())["albums"] == changed


def test_partial_results_survive_throttling_and_only_missing_work_resumes(covers, monkeypatch):
    c = covers
    fetch = server._album_response

    def limited(aid, token):
        return response(aid, 429) if aid == "b" * 22 else fetch(aid, token)

    monkeypatch.setattr(server, "_album_response", limited)
    c.web.post(REFRESH, json=BODY)
    state = done(c)
    assert state["ready"] == 1 and state["problem"] == "limited" and 68 <= state["retry_after"] <= 70
    assert not c.web.post(REFRESH, json=BODY).get_json()["running"]
    monkeypatch.setattr(server, "_album_response", fetch)
    c.job.retry_at = 0
    c.web.post(REFRESH, json=BODY)
    assert done(c)["ready"] == 2
    assert c.calls == ["a" * 22, "b" * 22]


@pytest.mark.parametrize("kind", ["storage", "network", "credentials"])
def test_failures_leave_originals_and_a_retry(covers, monkeypatch, kind):
    c = covers

    def fail(*args):
        if kind == "storage":
            raise OSError("read-only disk")
        raise requests.Timeout("do not leak token")

    if kind == "storage":
        monkeypatch.setattr(vinyl_covers, "cache_grid_images", fail)
    elif kind == "network":
        monkeypatch.setattr(server, "_album_response", fail)
    else:
        monkeypatch.setattr(server, "get_client_token", lambda: None)
    c.web.post(REFRESH, json=BODY)
    state = done(c)
    assert state["problem"] == kind and state["retry_after"] > 0 and "token" not in str(state)
    assert not state["ready"] and c.path.read_bytes() == c.raw
    assert library.load_vinyls(c.path) == c.cached


def test_recheck_before_expiry_and_expired_crate_fallback(covers, monkeypatch):
    c = covers
    now = int(time.time())
    monkeypatch.setattr(library.time, "time", lambda: now)
    c.web.post(REFRESH, json=BODY)
    first = done(c)
    now += 86400 - 1
    assert c.web.get(STATUS).get_json()["pending"] == 0
    now += 1
    assert c.web.get(STATUS).get_json()["pending"] == 2
    c.web.post(REFRESH, json=BODY)
    second = done(c)
    assert second["expires_at"] == first["expires_at"] + 86400
    snapshot = {"sections": [{"id": "vinyls", "items": library.load_vinyls(c.path)}]}
    now = second["expires_at"]
    rows = library.with_grid_covers(c.path, snapshot)["sections"][0]["items"]
    assert all("grid_image" not in item for item in rows)
    assert all("grid_image" in item for item in snapshot["sections"][0]["items"])
    assert c.web.get(STATUS).get_json()["ready"] == 0
