"""The optional grid index must never become a dependency of Vinyl browsing."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import server
import vinyl_library as vinyl
from scripts import prepare_vinyl_grid as tool

BASE = "https://i.scdn.co/image/"
FULL, SMALL = BASE + "Large", BASE + "Medium"
ALBUM = {
    "uri": "spotify:album:" + "a" * 22,
    "image": FULL,
    "title": "First",
    "subtitle": "Artist",
    "edition_note": "Mono",
}
OTHER = {**ALBUM, "uri": "spotify:album:" + "b" * 22, "availability": "unavailable"}


def image(url, n):
    return {"url": url, "width": n, "height": n}


def details(item=ALBUM):
    return {
        "id": item["uri"].split(":")[-1],
        "uri": item["uri"],
        "images": [image(FULL, 640), image(SMALL, 300), image(BASE + "Tiny", 64)],
    }


def catalog(path, *entries):
    path.write_text(json.dumps({"albums": entries, "import_notes": ["private"]}))


@pytest.fixture
def path(tmp_path):
    target = tmp_path / "records.json"
    catalog(target, ALBUM, OTHER)
    return target


def test_lookup_exposes_variant_only_for_its_own_cover(monkeypatch):
    album_id = details()["id"]
    monkeypatch.setattr(server, "_album_cache", {})
    monkeypatch.setattr(server, "get_client_token", lambda: "catalog-token")
    calls = []

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=details)

    monkeypatch.setattr(server._http, "get", fetch)
    album = server.lookup_album(album_id)
    assert album["image"] == FULL and album["grid_image"] == SMALL
    assert server.lookup_album(album_id) == album
    assert len(calls) == 1 and calls[0][0] == f"{server.SPOTIFY_API_BASE}/albums/{album_id}"
    assert calls[0][1]["allow_redirects"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"id": "b" * 22},
        {"uri": OTHER["uri"]},
        {"id": None},
        {"images": None},
        {"images": [image(BASE + "NewEdition", 640), image(SMALL, 300)]},
        {"images": [image(FULL, 640), image(FULL, 300)]},
        {"images": [image(FULL, 300), image(SMALL, 300)]},
        {"images": [image(FULL, 640), image(SMALL + "?token", 300)]},
        {"images": [image(FULL, 640), image(SMALL, 64)]},
        {"images": [image(FULL, 640), image("/static/cover", 300)]},
    ],
)
def test_requires_confirmed_album_original_and_size(change):
    assert not server._verified_grid_image({**details(), **change}, details()["id"], FULL)


def test_disposable_index_binds_art_and_edition_and_preserves_inventory(path, monkeypatch):
    raw = path.read_bytes()
    cache = Path(vinyl._grid_path(path))
    first = vinyl.grid_key(ALBUM)
    second = vinyl.grid_key(OTHER)
    assert first != second
    assert vinyl.cache_grid_images(path, {second: SMALL}) == 1
    assert vinyl.cache_grid_images(path, {first: BASE + "Second"}) == 1
    assert cache.stat().st_mode & 0o777 == 0o600
    assert {k: v["url"] for k, v in json.loads(cache.read_text()).items()} == {
        first: BASE + "Second",
        second: SMALL,
    }
    assert path.read_bytes() == raw
    monkeypatch.setattr(server, "get_client_token", lambda: pytest.fail("no metadata requests"))
    items = vinyl.load_vinyls(path)
    assert items[0]["grid_image"] == BASE + "Second" and items[0]["image"] == FULL
    assert items[1]["grid_image"] == SMALL and items[1]["playable"] is False
    assert items[1]["edition_note"] == "Mono"
    catalog(path, dict(ALBUM, image=BASE + "Changed"), OTHER)
    assert "grid_image" not in vinyl.load_vinyls(path)[0]
    # An in-flight metadata lookup cannot reattach stale art after a correction.
    assert vinyl.cache_grid_images(path, {first: SMALL}) == 0
    assert list(json.loads(cache.read_text())) == [second]
    cache.unlink()
    assert all("grid_image" not in item for item in vinyl.load_vinyls(path))


def test_expiry_is_per_cover_and_unrelated_additions_cannot_extend_it(path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(vinyl.time, "time", lambda: now)
    assert vinyl.cache_grid_images(path, {vinyl.grid_key(ALBUM): SMALL}) == 1
    now += 100
    assert vinyl.cache_grid_images(path, {vinyl.grid_key(OTHER): SMALL}) == 1
    now += vinyl.GRID_TTL_SECONDS - 100
    assert [item.get("grid_image") for item in vinyl.load_vinyls(path)] == [None, SMALL]
    now += 100
    assert all("grid_image" not in item for item in vinyl.load_vinyls(path))


def test_index_cannot_follow_or_replace_a_link(path):
    sibling = path.parent / "another"
    sibling.write_bytes(b"{}")
    cache = Path(vinyl._grid_path(path))
    cache.symlink_to(sibling)
    with pytest.raises(OSError):
        vinyl.cache_grid_images(path, {vinyl.grid_key(ALBUM): SMALL})
    assert cache.is_symlink() and sibling.read_bytes() == b"{}"
    assert all("grid_image" not in item for item in vinyl.load_vinyls(path))


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b"[]",
        b"x" * (vinyl.MAX_GRID_BYTES + 1),
        *[
            json.dumps(
                {vinyl.grid_key(ALBUM): {"url": url, "expires": int(vinyl.time.time()) + 500}}
            ).encode()
            for url in (FULL, None, [], "https://invalid.example/cover", SMALL + "?key=x", "/static/test")
        ],
    ],
)
def test_bad_index_always_uses_original(path, raw):
    Path(vinyl._grid_path(path)).write_bytes(raw)
    item = vinyl.load_vinyls(path)[0]
    assert item["image"] == FULL and "grid_image" not in item


def test_failed_replace_preserves_previous_index_and_catalog(path, monkeypatch):
    raw = path.read_bytes()
    vinyl.cache_grid_images(path, {vinyl.grid_key(ALBUM): SMALL})
    cache = Path(vinyl._grid_path(path))
    before = cache.read_bytes()

    def fail(*_):
        raise OSError("read-only device")

    monkeypatch.setattr(vinyl.os, "replace", fail)
    with pytest.raises(OSError):
        vinyl.cache_grid_images(path, {vinyl.grid_key(OTHER): SMALL})
    assert cache.read_bytes() == before and path.read_bytes() == raw
    assert not list(path.parent.glob(".vinyl-grid-*"))


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(tool.time, "sleep", lambda seconds: None)
    backend = SimpleNamespace(
        get_client_token=lambda: "secret",
        calls=[],
        replies=[],
        _verified_grid_image=server._verified_grid_image,
    )

    def request(identifier, token):
        assert token == "secret"
        backend.calls.append(identifier)
        response = backend.replies.pop(0)
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(
            status_code=response if isinstance(response, int) else 200,
            json=lambda: response,
            headers={"Retry-After": "45"},
        )

    backend._album_response = request
    return backend


def test_default_is_read_only_and_write_resumes_without_repeat_calls(path, app, capsys):
    raw = path.read_bytes()
    app.replies = [details(), details(OTHER)]
    assert tool.prepare(app, path) == 0
    assert list(path.parent.iterdir()) == [path] and path.read_bytes() == raw
    app.replies = [details(), 429]
    assert tool.prepare(app, path, True) == 1
    items = vinyl.load_vinyls(path)
    assert items[0]["grid_image"] == SMALL and "grid_image" not in items[1]
    app.replies = [details(OTHER)]
    assert tool.prepare(app, path, True) == 0
    assert app.calls[-1] == details(OTHER)["id"] and len(app.calls) == 5
    app.get_client_token = lambda: pytest.fail("a full index needs no token")
    assert tool.prepare(app, path, True) == 0
    assert path.read_bytes() == raw and all(item["grid_image"] == SMALL for item in vinyl.load_vinyls(path))
    output = capsys.readouterr().out
    assert "45 seconds" in output
    assert all(secret not in output for secret in [FULL, SMALL, "secret", "First", details()["id"]])


@pytest.mark.parametrize("error", [401, 403, 429, 500, requests.Timeout("network")])
def test_backfill_stops_on_errors_without_bursting(path, app, error):
    app.replies = [error]
    assert tool.prepare(app, path, True) == 1
    assert len(app.calls) == 1 and not Path(vinyl._grid_path(path)).exists()


def test_local_cover_and_missing_album_do_not_block_other_records(path, app):
    local = dict(ALBUM, image="/static/custom.jpg", uri="spotify:album:" + "c" * 22)
    catalog(path, local, ALBUM, OTHER)
    app.replies = [404, details(OTHER)]
    assert tool.prepare(app, path, True) == 0
    assert app.calls == [details()["id"], details(OTHER)["id"]]
    assert [item.get("grid_image") for item in vinyl.load_vinyls(path)] == [None, None, SMALL]
