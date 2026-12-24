"""Start the real serve.sh: Flask's test client skips Waitress and its flags."""

import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

import pytest

pytest.importorskip("waitress")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def port(tmp_path_factory):
    home = tmp_path_factory.mktemp("live")
    shutil.copy(ROOT / "serve.sh", home / "serve.sh")
    launcher = home / "venv/bin/waitress-serve"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m waitress "$@"\n')
    launcher.chmod(0o755)
    config = home / "config.json"
    config.write_text(json.dumps({"public_base_url": "https://display.example"}))
    config.chmod(0o600)
    with socket.create_server(("127.0.0.1", 0)) as probe:
        number = probe.getsockname()[1]
    env = {key: value for key, value in os.environ.items()
           if key not in ("SESSION_COOKIE_SECURE", "PUBLIC_BASE_URL", "MAX_SSE_CLIENTS")}
    env.update({
        "PYTHONPATH": os.pathsep.join([str(ROOT)] + [path for path in sys.path if path]),
        "PYTHONDONTWRITEBYTECODE": "1",
        "SPOTIFY_DISPLAY_CONFIG": str(config),
        "SPOTIFY_STATE_FILE": str(home / "state.json"),
        "SPOTIFY_DISPLAY_DISABLE_BACKGROUND": "1",
        "GO_LIBRESPOT_API_BASE": "http://127.0.0.1:1",
        "OWNER_TOKEN": "test-owner-token",
        "DISPLAY_HOST": "127.0.0.1",
        "DISPLAY_PORT": str(number),
    })
    process = subprocess.Popen(["bash", str(home / "serve.sh")], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail(process.stdout.read().decode())
            try:
                socket.create_connection(("127.0.0.1", number), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        yield number
    finally:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def call(port, path, host="127.0.0.1", method="GET", body=None, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {name.replace("_", "-"): value for name, value in headers.items()}
    if body is not None:
        body = json.dumps(body)
        headers["Content-Type"] = "application/json"
    connection.request(method, path, body=body, headers={"Host": host, **headers})
    return connection, connection.getresponse()


def test_forwarded_requests_never_inherit_kiosk_trust(port):
    assert call(port, "/api/auth/status")[1].status == 200
    for name, value in (("X_Forwarded_For", "192.168.1.9"), ("X_Forwarded_Proto", "https"),
                        ("X_Forwarded_Host", "display.example"), ("Forwarded", "for=192.168.1.9"),
                        ("Via", "1.1 proxy")):
        assert call(port, "/api/auth/status", **{name: value})[1].status == 401, name


def test_http_owner_login_is_refused_with_a_reason_not_a_lost_cookie(port):
    _, response = call(port, "/api/auth/owner", host="pi5.local", method="POST",
                       body={"token": "test-owner-token"})
    assert response.status == 409
    assert response.getheader("Set-Cookie") is None
    assert "plain http" in json.loads(response.read())["error"]


def test_kiosk_always_gets_a_live_stream_and_reload_replaces_its_old_one(port):
    lan, first = call(port, "/api/events", host="pi5.local")
    assert first.status == 200
    assert call(port, "/api/events", host="pi5.local")[1].status == 503
    old, kiosk = call(port, "/api/events")
    assert kiosk.status == 200 and kiosk.readline().startswith(b"event:")

    new, reloaded = call(port, "/api/events")  # the old stream is still open

    assert reloaded.status == 200 and reloaded.readline().startswith(b"event:")
    kiosk.read()  # returns because the server ended the superseded stream
    for connection in (lan, old, new):
        connection.close()
