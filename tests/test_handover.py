"""A resume must transfer the queue and never silently play another account."""
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
from types import SimpleNamespace
import urllib.error

import pytest
import server


@pytest.fixture
def handover(monkeypatch):
    server.app.config.update(TESTING=True, SECRET_KEY="handover-test")
    server._rate_buckets.clear()
    monkeypatch.setattr(server, "_maybe_prune_expired_profiles", lambda: None)
    monkeypatch.setattr(server, "load_config", lambda: {"spotify_handover": {"account_id": "owner"}})
    monkeypatch.setattr(server, "read_go_librespot_state", lambda: (True, None))
    monkeypatch.setattr(server, "_receiver_context", lambda: {
        "account_id": "owner", "receiver_alias": "owner-alias", "profile_epoch": "epoch"})
    monkeypatch.setattr(server, "_profile_by_id", lambda _: {"kind": "household", "scopes": list(server.PLAYBACK_SCOPES)})
    monkeypatch.setattr(server, "get_user_token", lambda *_: "private-token")
    monkeypatch.setattr(server, "_profile_epoch_matches", lambda *_: True)
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    calls = []

    def get(url, **kwargs):
        calls.append(("GET", url))
        body = ({"username": "owner-alias", "device_id": "pi", "device_name": "Pi Display"}
                if url.endswith("/status") else {"device": {"id": "pi"}, "is_playing": True})
        return SimpleNamespace(status_code=200, json=lambda: body)

    def put(url, **kwargs):
        calls.append(("PUT", url, kwargs))
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(server._http, "get", get)
    monkeypatch.setattr(server._http, "put", put)
    return server.app.test_client(), calls


def test_transfer_preserves_queue_by_sending_only_device_and_play(handover):
    web, calls = handover
    response = web.post("/api/playback/transfer", base_url="http://127.0.0.1")
    assert response.status_code == 200
    transfer = next(c for c in calls if c[0] == "PUT")
    assert transfer[1].endswith("/me/player")
    assert transfer[2]["json"] == {"device_ids": ["pi"], "play": True}
    assert "private-token" not in response.get_data(as_text=True)


@pytest.mark.parametrize("failure", ["guest", "scope", "expired", "changed"])
def test_wrong_account_or_authority_never_transfers(handover, monkeypatch, failure):
    web, calls = handover
    if failure == "guest":
        monkeypatch.setattr(server, "_receiver_context", lambda: {"account_id": "guest"})
    elif failure == "scope":
        monkeypatch.setattr(server, "_profile_by_id", lambda _: {"kind": "household", "scopes": []})
    elif failure == "expired":
        monkeypatch.setattr(server, "get_user_token", lambda *_: None)
    else:
        monkeypatch.setattr(server, "_profile_epoch_matches", lambda *_: False)
    assert web.post("/api/playback/transfer", base_url="http://127.0.0.1").status_code in (409, 503)
    assert not any(c[0] == "PUT" for c in calls)


def test_remote_caller_cannot_take_owner_session(handover):
    web, calls = handover
    assert web.post("/api/playback/transfer", environ_base={"REMOTE_ADDR": "192.168.1.50"}).status_code == 401
    assert not calls


def test_unconfirmed_transfer_is_not_reported_as_success(handover, monkeypatch):
    web, calls = handover
    old_get = server._http.get

    def get(url, **kwargs):
        if url.endswith("/status"):
            return old_get(url, **kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"device": {"id": "kitchen"}, "is_playing": True})

    monkeypatch.setattr(server._http, "get", get)
    assert web.post("/api/playback/transfer", base_url="http://127.0.0.1").status_code == 504


def test_transfer_waits_for_a_restarted_receiver_to_register(handover, monkeypatch):
    web, _calls = handover
    answers = iter([404, 404, 204])
    monkeypatch.setattr(server._http, "put", lambda *_a, **_k: SimpleNamespace(status_code=next(answers)))
    assert web.post("/api/playback/transfer", base_url="http://127.0.0.1").status_code == 200


def test_transfer_retry_stops_when_a_guest_takes_the_receiver(handover, monkeypatch):
    web, _calls = handover
    puts = []
    monkeypatch.setattr(server._http, "put", lambda *_a, **_k: puts.append(1) or SimpleNamespace(status_code=404))
    monkeypatch.setattr(server, "_profile_epoch_matches", lambda *_: not puts)
    assert web.post("/api/playback/transfer", base_url="http://127.0.0.1").status_code == 409
    assert len(puts) == 1


def test_failures_say_whether_playback_may_already_have_moved(handover, monkeypatch):
    web, _calls = handover
    def transfer():
        return web.post("/api/playback/transfer", base_url="http://127.0.0.1").get_json()
    monkeypatch.setattr(server._http, "put", lambda *_a, **_k: SimpleNamespace(status_code=500))
    assert transfer()["accepted"] is False

    def timeout(*_a, **_k):
        raise server.requests.Timeout()
    monkeypatch.setattr(server._http, "put", timeout)
    assert transfer()["accepted"] is True


def test_preflight_checks_the_grant_without_needing_the_receiver(handover, monkeypatch):
    web, calls = handover
    def preflight(**kwargs):
        return web.post("/api/playback/transfer/preflight", base_url="http://127.0.0.1", **kwargs)
    monkeypatch.setattr(server, "_receiver_context", lambda: {"account_id": "guest"})
    monkeypatch.setattr(server, "_profile_access_token", lambda *_: "private-token")
    response = preflight()
    assert response.status_code == 200 and "private-token" not in response.get_data(as_text=True)
    monkeypatch.setattr(server, "_profile_access_token", lambda *_: None)
    assert preflight().status_code == 503
    monkeypatch.setattr(server, "_profile_by_id", lambda _: {"kind": "household", "scopes": []})
    assert preflight().status_code == 409
    assert preflight(environ_base={"REMOTE_ADDR": "192.168.1.50"}).status_code == 401
    assert not calls


OWNER = {"username": "owner-alias", "data": "owner-secret"}


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    """The helper with a fake receiver unit that logs in from state.json."""
    spec = importlib.util.spec_from_file_location("resume_spotify", Path(__file__).parents[1] / "scripts/resume_spotify.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    (tmp_path / "go-librespot").mkdir()
    state_path = tmp_path / "go-librespot/state.json"
    original = {"device_id": "stable-id", "last_volume": 36, "credentials": {"username": "guest", "data": "guest-secret"}}
    state_path.write_text(json.dumps(original))
    (tmp_path / "owner.json").write_text(json.dumps(OWNER))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"spotify_handover": {"account_id": "owner", "receiver_credentials_file": str(tmp_path / "owner.json")},
        "spotify_profiles": {"profiles": {"owner": {"kind": "household", "receiver_aliases": ["owner-alias"]}}}}))
    fake = SimpleNamespace(helper=helper, config=config, original=original, running=True, calls=[], fail=[],
                           state=lambda: json.loads(state_path.read_text()), marker=tmp_path / "marker")

    def service(action):
        fake.calls.append(action)
        if action in fake.fail:
            fake.fail.remove(action)
            raise subprocess.TimeoutExpired("systemctl", 40)
        if action in ("start", "stop"):
            fake.running = action == "start"

    monkeypatch.setattr(helper, "SWAP_MARKER", fake.marker)
    monkeypatch.setattr(helper, "receiver_service", service)
    monkeypatch.setattr(helper, "receiver_username", lambda: fake.state()["credentials"]["username"] if fake.running else None)
    monkeypatch.setattr(helper.time, "sleep", lambda _: None)
    handlers = {name: signal.getsignal(name) for name in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    yield fake
    for name, handler in handlers.items():
        signal.signal(name, handler)


def assert_guest_restored(receiver):
    assert receiver.running and receiver.state() == receiver.original
    assert not receiver.marker.exists()


def test_successful_swap_keeps_the_household_login(receiver):
    result = receiver.helper.restore_receiver(receiver.config, lambda: {"status": "ok"})
    assert result == {"status": "ok"} and receiver.running
    assert receiver.state() == {**receiver.original, "credentials": OWNER}
    assert receiver.calls == ["stop", "start"] and not receiver.marker.exists()


@pytest.mark.parametrize("fail", [["stop"], ["start"], ["start", "stop"], ["start", "start", "reset-failed"]])
def test_receiver_always_comes_back_when_systemctl_fails(receiver, fail):
    receiver.fail = list(fail)
    with pytest.raises(subprocess.TimeoutExpired):
        receiver.helper.restore_receiver(receiver.config)
    assert_guest_restored(receiver)


def test_unstartable_receiver_leaves_the_marker_for_the_watchdog(receiver):
    receiver.fail = ["start"] * 4
    with pytest.raises(subprocess.TimeoutExpired):
        receiver.helper.restore_receiver(receiver.config)
    assert receiver.marker.exists() and receiver.state() == receiver.original


def test_termination_mid_swap_restores_the_previous_listener(receiver, monkeypatch):
    service = receiver.helper.receiver_service

    def terminated(action):
        service(action)
        if action == "stop" and receiver.calls == ["stop"]:
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(receiver.helper, "receiver_service", terminated)
    receiver.helper._set_signals(receiver.helper._interrupt)
    with pytest.raises(receiver.helper.Interrupted):
        receiver.helper.restore_receiver(receiver.config)
    assert_guest_restored(receiver)


def run_main(receiver, monkeypatch, capsys, responses):
    def request(url, method="GET", timeout=3):
        status, body = responses[url.rsplit("/", 1)[-1]]
        if status is TimeoutError:
            raise TimeoutError()
        if status != 200:
            raise urllib.error.HTTPError(url, status, "", {}, io.BytesIO(json.dumps(body).encode()))
        return body
    monkeypatch.setattr(receiver.helper, "request_json", request)
    monkeypatch.setattr("sys.argv", ["resume_spotify.py", "--config", str(receiver.config)])
    code = receiver.helper.main()
    return code, json.loads(capsys.readouterr().out)


READY = (200, {"status": "ok"})


def test_unusable_grant_never_interrupts_the_current_listener(receiver, monkeypatch, capsys):
    code, result = run_main(receiver, monkeypatch, capsys, {"preflight": (409, {"error": "Link Spotify again"})})
    assert code == 1 and result == {"error": "Link Spotify again"}
    assert receiver.calls == []


@pytest.mark.parametrize("answer", [(409, {"error": "no"}), (502, {"error": "no", "accepted": False})])
def test_refused_transfer_gives_the_receiver_back(receiver, monkeypatch, capsys, answer):
    code, result = run_main(receiver, monkeypatch, capsys, {"preflight": READY, "transfer": answer})
    assert code == 1 and result["error"] == "no"
    assert_guest_restored(receiver)


@pytest.mark.parametrize("answer", [(504, {"error": "unconfirmed", "accepted": True}), (500, None), (TimeoutError, None)])
def test_transfer_that_may_be_playing_is_left_alone(receiver, monkeypatch, capsys, answer):
    code, _result = run_main(receiver, monkeypatch, capsys, {"preflight": READY, "transfer": answer})
    assert code == 1 and receiver.calls == ["stop", "start"]
    assert receiver.state()["credentials"] == OWNER


def test_malformed_config_still_answers_with_json(receiver, monkeypatch, capsys):
    receiver.config.write_text(json.dumps({"spotify_handover": "yes"}))
    code, result = run_main(receiver, monkeypatch, capsys, {"preflight": READY})
    assert code == 1 and "error" in result


def test_receiver_restore_preserves_device_and_rolls_back_failed_login(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("resume_spotify", Path(__file__).parents[1] / "scripts/resume_spotify.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    (tmp_path / "go-librespot").mkdir()
    state_path = tmp_path / "go-librespot/state.json"
    original = {"device_id": "stable-id", "last_volume": 36, "credentials": {"username": "guest", "data": "guest-secret"}}
    state_path.write_text(json.dumps(original))
    credentials_path = tmp_path / "owner.json"
    owner = {"username": "owner-alias", "data": "owner-secret"}
    credentials_path.write_text(json.dumps(owner))
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"spotify_handover": {"account_id": "owner", "receiver_credentials_file": str(credentials_path)},
        "spotify_profiles": {"profiles": {"owner": {"kind": "household", "receiver_aliases": ["owner-alias"]}}}}))
    monkeypatch.setattr(helper, "receiver_username", lambda: "guest")
    monkeypatch.setattr(helper.time, "sleep", lambda _: None)
    starts = []
    monkeypatch.setattr(helper, "receiver_service", lambda action: starts.append((action, json.loads(state_path.read_text()))))
    monkeypatch.setattr(helper, "_set_signals", lambda _: None)
    monkeypatch.setattr(helper, "SWAP_MARKER", tmp_path / "marker")
    with pytest.raises(RuntimeError, match="could not reconnect"):
        helper.restore_receiver(config_path)
    attempted = next(state for action, state in starts if action == "start")
    assert attempted == {**original, "credentials": owner}
    assert json.loads(state_path.read_text()) == original
    assert state_path.stat().st_mode & 0o777 == 0o600
