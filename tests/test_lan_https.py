"""Phone pairing ingress: certificate gate and the real nginx rate limits."""
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]
HOST = "player.example.com"


def settings(tmp_path, port=5000):
    for name in ("cert.pem", "key.pem"):
        (tmp_path / name).write_text("-----BEGIN CERTIFICATE-----\n")
        (tmp_path / name).chmod(0o600)
    path = tmp_path / "lan.json"
    path.write_text(json.dumps({
        "public_host": HOST, "lan_listen_address": "192.168.50.20",
        "lan_allow_cidr": "192.168.50.0/24", "flask_port": port,
        "tls_certificate_path": str(tmp_path / "cert.pem"),
        "tls_private_key_path": str(tmp_path / "key.pem"),
    }))
    return path


@pytest.mark.skipif(shutil.which("jq") is None, reason="the installer needs jq")
@pytest.mark.parametrize("answer,accepted", [
    (f"Hostname {HOST} does match certificate", True),
    (f"Hostname {HOST} does NOT match certificate", False),
])
def test_certificate_for_another_host_is_refused_whatever_openssl_exits_with(tmp_path, answer, accepted):
    commands = tmp_path / "bin"
    commands.mkdir()
    # OpenSSL 3.0 reports a mismatch but still exits 0.
    (commands / "openssl").write_text(
        f"#!/bin/bash\ncase \"$*\" in *checkhost*) echo '{answer}';; *dgst*) echo same;; esac\n")
    (commands / "stat").write_text("#!/bin/bash\necho 600\n")
    for name in ("openssl", "stat"):
        (commands / name).chmod(0o755)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "public_base_url": f"https://{HOST}", "redirect_uri": f"https://{HOST}/callback"}))
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/install-lan-https.sh"), "--settings", str(settings(tmp_path)),
         "--output", str(tmp_path / "site.conf")], text=True, capture_output=True, timeout=30,
        env=os.environ | {"PATH": f"{commands}:{os.environ['PATH']}", "CA_BUNDLE": str(config),
                          "SPOTIFY_DISPLAY_CONFIG": str(config)})
    assert (result.returncode == 0) is accepted, result.stderr
    assert ("does not cover" in result.stderr) is not accepted


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def ingress(tmp_path):
    """The shipped site in a private nginx: plain HTTP on loopback, stub upstream."""
    if shutil.which("nginx") is None:
        pytest.skip("nginx is not installed")

    class Upstream(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    site = tmp_path / "site.conf"
    subprocess.run([sys.executable, str(ROOT / "scripts/render_lan_https.py"),
                    str(settings(tmp_path, upstream.server_port)), str(site)], check=True, capture_output=True)
    port = free_port()
    text = re.sub(r"(?s)server \{\s+listen \S+ ssl default_server;.*?\n\}\n", "", site.read_text())
    text = re.sub(r"(?m)^\s*ssl_.*\n", "", text)
    text = text.replace("192.168.50.20:443 ssl", f"127.0.0.1:{port}").replace("192.168.50.0/24", "127.0.0.0/8")
    site.write_text(text)
    (tmp_path / "nginx.conf").write_text(f"""
daemon off; master_process off; pid {tmp_path}/pid; error_log {tmp_path}/error.log;
events {{}}
http {{
  client_body_temp_path {tmp_path}/b; proxy_temp_path {tmp_path}/p; fastcgi_temp_path {tmp_path}/f;
  uwsgi_temp_path {tmp_path}/u; scgi_temp_path {tmp_path}/s;
  include {site};
}}""")
    process = subprocess.Popen(["nginx", "-p", str(tmp_path), "-c", str(tmp_path / "nginx.conf")],
                               stderr=subprocess.PIPE, text=True)

    def get(path):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", path, headers={"Host": HOST})
            return connection.getresponse().status
        finally:
            connection.close()

    try:
        for _ in range(100):
            assert process.poll() is None, process.stderr.read()
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        yield get
    finally:
        process.terminate()
        process.wait(timeout=5)
        upstream.shutdown()
        upstream.server_close()


@pytest.mark.parametrize("path", ["/pair/000000000000", "/join?pair=wrong"])
def test_one_phone_cannot_use_up_everyones_pairing_attempts(ingress, path):
    answers = [ingress(path) for _ in range(20)]
    assert answers[:5] == [200] * 5
    assert answers[-1] == 429
    # server.py allows 20 a minute for the whole network.
    assert answers.count(200) + 6 < 20


def test_ordinary_pairing_pages_are_not_rate_limited(ingress):
    assert [ingress(path) for path in ("/join", "/login", "/callback?code=x", "/connect") * 5] == [200] * 20
