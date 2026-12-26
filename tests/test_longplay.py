"""Round UI release gates. Isolated from the real receiver, settings and vinyl."""

import json
import pytest

import longplay
import server
from test_library_owner import ALBUM, REMOTE, TRACK, library_client

DISPLAY = "/api/longplay/display"
PRESS = "/api/longplay/pressing"
KEY = "c" * 22
URI = "spotify:album:" + KEY
CTX = {"uri": URI, "profile_epoch": "library-epoch"}
TRACKS = [
    dict(TRACK, uri="spotify:track:" + k * 22, number=i + 1)
    for i, k in enumerate("defg")
]
META = {"total_tracks": len(TRACKS)}
RECORD = dict(ALBUM, uri=URI, id="vinyl-" + KEY)


@pytest.fixture
def panel(library_client, tmp_path, monkeypatch):
    web, _ = library_client
    path = tmp_path / "vinyls.json"
    path.write_text(json.dumps({"albums": [RECORD]}))
    monkeypatch.setattr(server, "VINYLS_FILE", str(path))
    monkeypatch.setattr(server, "_album_tracks_cache", {KEY: TRACKS})
    monkeypatch.setattr(server, "_album_cache", {KEY: META})
    server._crate_cache["payload"]["sections"].append(
        {"id": "vinyls", "items": [RECORD]}
    )
    monkeypatch.setattr(longplay, "_receipts", longplay.OrderedDict())
    return web


def test_local_opt_in_and_revert(panel, tmp_path):
    def shows_longplay(url="/", **kwargs):
        r = panel.get(url, **kwargs)
        assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"]
        return b"longplay/controller.js" in r.data

    assert not shows_longplay()
    assert shows_longplay("/?longplay=1")
    assert not shows_longplay("/?longplay=1", environ_base=REMOTE)
    assert not shows_longplay("/?longplay=1", headers={"X-Forwarded-Host": "localhost"})
    assert (
        panel.post(DISPLAY, json={"player": "longplay", "speed": "record"}).status_code
        == 200
    )
    assert shows_longplay() and not shows_longplay("/?classic=1")
    assert not shows_longplay(environ_base=REMOTE)
    assert b"change-interface" in panel.get("/owner").data
    assert b"change-interface" not in panel.get("/owner", environ_base=REMOTE).data
    assert (
        panel.post(DISPLAY, json={"player": "classic"}).get_json()["speed"] == "record"
    )
    assert not shows_longplay()
    assert (tmp_path / "longplay-panel.json").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "data",
    [{}, [], {"speed": 3}, {"player": "test"}, {"finish": "sunburst", "url": "x"}],
)
def test_display_unknown_fields(panel, data, tmp_path):
    assert panel.post(DISPLAY, json=data).status_code == 400
    assert not (tmp_path / "longplay-panel.json").exists()


@pytest.mark.parametrize(
    "headers",
    [
        {"Via": "proxy"},
        {"X-Forwarded-For": "192.168.10.1"},
        {"Origin": "https://evil.test"},
    ],
)
def test_no_interface_changes_by_proxy(panel, headers):
    assert panel.post(
        DISPLAY, json={"player": "longplay"}, headers=headers
    ).status_code in (401, 403)


def test_bad_preference_boots_classic(panel, tmp_path):
    file = tmp_path / "longplay-panel.json"
    file.write_text('{"player":"longplay","player":"classic"}')
    original = file.read_bytes()
    assert b"longplay/controller.js" not in panel.get("/").data
    assert panel.post(DISPLAY, json={"player": "longplay"}).status_code == 503
    assert original == file.read_bytes()


def test_private_endpoints_require_owner(panel):
    for path in ["/api/longplay/lengths", "/api/library/item?pressing=1"]:
        assert (
            panel.get(path, query_string=None, environ_base=REMOTE).status_code == 401
        )
    for path in [PRESS, DISPLAY]:
        assert panel.post(path, json={}, environ_base=REMOTE).status_code == 401
    assert (
        RECORD["title"].encode()
        not in panel.get("/longplay/pressings", environ_base=REMOTE).data
    )


def get_notes(web):
    return web.get("/api/library/item", query_string=dict(CTX, pressing=1)).get_json()[
        "pressing"
    ]


def note(web):
    return {
        **CTX,
        **get_notes(web),
        "shelf": "H4",
        "note": "A shared copy",
        "side_b": 2,
    }


def test_revision_check_and_track_reorder(panel, tmp_path):
    original = (tmp_path / "vinyls.json").read_bytes()
    data = note(panel)
    assert len(data["order"]) == 64
    assert panel.post(PRESS, json=data).status_code == 200
    assert "pressing" not in panel.get("/api/library/item", query_string=CTX).get_json()
    assert get_notes(panel)["side_b"] == 2
    assert panel.post(PRESS, json=data).status_code == 409
    data["revision"] = get_notes(panel)["revision"]
    server._album_tracks_cache[KEY] = list(reversed(TRACKS))
    assert panel.post(PRESS, json=data).status_code == 409
    changed = get_notes(panel)
    assert changed["changed"] and changed["shelf"] == "H4" and not changed["side_b"]
    assert (tmp_path / "vinyls.json").read_bytes() == original
    assert URI in json.loads((tmp_path / "longplay-pressings.json").read_text())
    data.update(order=changed["order"], note="", shelf="", side_b=0)
    assert panel.post(PRESS, json=data).status_code == 200
    assert json.loads((tmp_path / "longplay-pressings.json").read_text()) == {}


@pytest.mark.parametrize(
    "change,code",
    [
        ({"uri": "spotify:album:" + "x" * 22}, 409),
        ({"uri": []}, 400),
        ({"side_b": True}, 400),
        ({"side_b": -1}, 400),
        ({"side_b": 4}, 400),
        ({"shelf": "x" * 19}, 400),
        ({"note": "\0"}, 400),
        ({"profile_epoch": "stale"}, 409),
        ({"extra": "hi"}, 400),
        ({"order": "1" * 64}, 409),
    ],
)
def test_invalid_edits(panel, tmp_path, change, code):
    assert panel.post(PRESS, json={**note(panel), **change}).status_code == code
    assert not (tmp_path / "longplay-pressings.json").exists()


def test_corrupt_store_preserved(panel, tmp_path):
    data = note(panel)
    path = tmp_path / "longplay-pressings.json"
    path.write_text("not a catalog")
    assert get_notes(panel) == {"unavailable": True}
    assert panel.post(PRESS, json=data).status_code == 503
    assert path.read_text() == "not a catalog"


def test_edition_disappears_during_read(panel, monkeypatch, tmp_path):
    data = note(panel)

    def read(*_):
        (tmp_path / "vinyls.json").write_text('{"albums":[]}')
        return TRACKS, META

    monkeypatch.setattr(server, "_library_detail_reads", read)
    assert panel.post(PRESS, json=data).status_code == 409
    assert not (tmp_path / "longplay-pressings.json").exists()


def test_lengths_require_complete_current_album(panel, monkeypatch):
    url = "/api/longplay/lengths?profile_epoch=library-epoch"
    monkeypatch.setattr(
        server, "lookup_album_tracks", lambda *_: pytest.fail("no network fallback")
    )
    assert panel.get(url).get_json()["lengths"] == {URI: 720000}
    server._album_tracks_cache[KEY] = TRACKS[:-1]
    assert panel.get(url).get_json()["lengths"] == {}
    server._album_tracks_cache[KEY] = [dict(TRACKS[0], duration_ms=False), *TRACKS[1:]]
    assert panel.get(url).get_json()["lengths"] == {}
    assert panel.get("/api/longplay/lengths?profile_epoch=other").status_code == 409


def test_album_confirmation_cannot_be_replayed(panel, monkeypatch):
    sent = []
    monkeypatch.setattr(
        server, "_queue_uri_local", lambda uri: (sent.append(uri) is None, "ok")
    )
    data = {**CTX, "confirmation": "3" * 32}
    monkeypatch.setattr(server, "lookup_album_tracks", lambda _: TRACKS)
    assert panel.post("/api/library/queue", json=data).status_code == 200
    for key in [data["confirmation"], {}, None, "invalid"]:
        assert (
            panel.post(
                "/api/library/queue", json={**data, "confirmation": key}
            ).status_code
            == 409
        )
    assert sent == [row["uri"] for row in TRACKS]
    for i in range(100):
        assert longplay.claim_confirmation(f"{i:032x}", "library-epoch")
    assert len(longplay._receipts) == 64
