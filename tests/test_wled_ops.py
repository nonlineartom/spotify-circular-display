import json
import os
from pathlib import Path
import subprocess
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

import numpy as np

import wled_sync


ROOT = Path(__file__).resolve().parents[1]


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_wled_device_config_is_bounded_and_supports_per_device_tuning():
    devices = wled_sync._normalize_devices({
        "devices": [
            {
                "host": "wled.local",
                "name": "x" * 100,
                "pixel_count": 10**9,
                "reverse": True,
                "phase_offset": -0.25,
                "brightness": 9,
                "gamma": 0,
            },
            {"host": "wled.local", "pixel_count": 1},
            {"host": "https://not-a-host/path", "pixel_count": 1},
            {"host": "8.8.8.8", "pixel_count": 1},
        ]
    })
    assert len(devices) == 1
    device = devices[0]
    assert device["pixel_count"] == wled_sync.MAX_PIXELS_PER_DEVICE
    assert len(device["name"]) == wled_sync.MAX_DEVICE_NAME_LENGTH
    assert device["reverse"] is True
    assert device["phase_offset"] == 0.75
    assert device["brightness"] == 1.0
    assert device["gamma"] == 0.5


def test_fetch_now_playing_distinguishes_idle_error_and_active(monkeypatch):
    monkeypatch.setattr(
        wled_sync.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse(status_code=204),
    )
    assert wled_sync.fetch_now_playing().state == "idle"

    monkeypatch.setattr(
        wled_sync.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse(status_code=200, payload=ValueError("bad")),
    )
    assert wled_sync.fetch_now_playing().state == "error"

    payload = {
        "is_playing": True,
        "progress_ms": "1200",
        "item": {
            "id": "track",
            "duration_ms": "4000",
            "album": {"album_type": "single", "images": [{"url": "https://img"}]},
        },
    }
    monkeypatch.setattr(
        wled_sync.requests,
        "get",
        lambda *_args, **_kwargs: FakeResponse(status_code=200, payload=payload),
    )
    result = wled_sync.fetch_now_playing()
    assert result.state == "active"
    assert result.snapshot["progress_ms"] == 1200
    assert result.snapshot["is_single"] is True
    assert "monotonic_time" in result.snapshot


def test_playback_tracker_retains_last_good_only_during_failure_grace():
    tracker = wled_sync.PlaybackTracker(failure_grace_seconds=8)
    snapshot = {"track_id": "one"}
    assert tracker._apply_result(wled_sync.PlaybackFetch("active", snapshot), 100)[0] == "active"
    assert tracker._apply_result(wled_sync.PlaybackFetch("error", error="timeout"), 105)[0] == "degraded"
    assert tracker.latest() == snapshot
    assert tracker._apply_result(wled_sync.PlaybackFetch("error", error="timeout"), 109)[0] == "unavailable"
    assert tracker.latest() is None
    tracker._apply_result(wled_sync.PlaybackFetch("active", snapshot), 110)
    assert tracker._apply_result(wled_sync.PlaybackFetch("idle"), 111)[0] == "idle"
    assert tracker.latest() is None


def test_frame_options_and_reverse_are_deterministic():
    palette = [(255, 0, 0), (0, 255, 0)]
    normal = wled_sync.build_frame(palette, 8, 0.2, 0.5, 0)
    reverse = wled_sync.build_frame(
        palette, 8, 0.2, 0.5, 0, reverse=True
    )
    normal_pixels = np.frombuffer(normal, dtype=np.uint8).reshape(-1, 3)
    reverse_pixels = np.frombuffer(reverse, dtype=np.uint8).reshape(-1, 3)
    np.testing.assert_array_equal(reverse_pixels, normal_pixels[::-1])
    dim = np.frombuffer(
        wled_sync.build_frame(palette, 8, 0.2, 0.5, 0, brightness=0.5),
        dtype=np.uint8,
    )
    assert dim.max() <= 128


def test_pause_keeps_play_cadence_until_motor_and_crossfade_settle():
    config = {"play_fps": 30, "pause_fps": 1}
    assert wled_sync._render_fps(config, False, 0.8, 0, 1.0) == 30
    assert wled_sync._render_fps(config, False, 0.0, 0, 0.4) == 30
    assert wled_sync._render_fps(config, False, 0.0, 0, 1.0) == 2


def test_interrupted_crossfade_snapshots_the_visible_palette():
    red = [(255, 0, 0)]
    blue = [(0, 0, 255)]
    green = [(0, 255, 0)]
    visible, target, started = wled_sync._start_palette_crossfade(
        red, blue, 10.0, green, 10.5
    )
    assert visible == [(128, 0, 128)]
    assert target == green
    assert started == 10.5


def test_onevent_uses_locked_atomic_runtime_state(tmp_path):
    state_file = tmp_path / "spotify-state.json"
    env = os.environ | {
        "SPOTIFY_STATE_FILE": str(state_file),
        "PLAYER_EVENT": "playing",
        "TRACK_ID": "spotify:track:abc",
        "DURATION_MS": "1234",
        "POSITION_MS": "100",
        "VOLUME": "32768",
    }
    subprocess.run(["bash", str(ROOT / "onevent.sh")], env=env, check=True)
    state = json.loads(state_file.read_text())
    assert state["track_id"] == "abc"
    assert state["is_playing"] is True
    env["PLAYER_EVENT"] = "network_down"
    subprocess.run(["bash", str(ROOT / "onevent.sh")], env=env, check=True)
    assert json.loads(state_file.read_text())["is_playing"] is False
    assert state_file.stat().st_mode & 0o777 == 0o660
    assert not list(tmp_path.glob(".spotify-state-*"))


def test_onevent_never_imports_from_the_directory_it_runs_in(tmp_path):
    # The watchdog runs it as root there, and the web server can write there.
    (tmp_path / "json.py").write_text("open('imported', 'w').close()\nraise SystemExit\n")
    env = os.environ | {"SPOTIFY_STATE_FILE": str(tmp_path / "state.json"), "PLAYER_EVENT": "network_down"}
    subprocess.run(["bash", str(ROOT / "onevent.sh")], env=env, cwd=tmp_path, check=True)
    assert not (tmp_path / "imported").exists()


def test_service_templates_render_without_tokens_or_graphical_cycle():
    replacements = {
        "@APP_USER@": "pi",
        "@APP_GROUP@": "spotify-display",
        "@APP_HOME@": "/home/pi",
        "@PROJECT_DIR@": "/home/pi/My Display",
        "@PROJECT_DIR_SYSTEMD@": "/home/pi/My\\x20Display",
        "@DISPLAY_PORT@": "5000",
    }
    for path in (ROOT / "services").glob("*.service"):
        rendered = path.read_text()
        for old, new in replacements.items():
            rendered = rendered.replace(old, new)
        assert "@APP_" not in rendered
        assert "@PROJECT_DIR@" not in rendered
        assert "@PROJECT_DIR_SYSTEMD@" not in rendered
        assert "@DISPLAY_PORT@" not in rendered
        if path.name in {"spotify-kiosk.service", "spotify-pygame.service"}:
            assert "After=graphical-session.target" not in rendered
            assert "PartOf=graphical-session.target" not in rendered
            assert "WantedBy=default.target" in rendered
            assert 'ExecStart="/home/pi/My Display/' in rendered
    path_unit = (ROOT / "services" / "spotify-wled.path").read_text()
    path_unit = path_unit.replace(
        "@PROJECT_DIR_SYSTEMD@", "/home/pi/My\\x20Display"
    )
    assert "@PROJECT_DIR@" not in path_unit
    assert "@PROJECT_DIR_SYSTEMD@" not in path_unit
    assert "PathChanged=/home/pi/My\\x20Display/config.json" in path_unit


def test_wled_launcher_exits_before_python_when_disabled(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"wled":{"enabled":false}}')
    result = subprocess.run(
        ["bash", str(ROOT / "wled-launch.sh")],
        env=os.environ | {"WLED_CONFIG_FILE": str(config)},
        text=True,
        capture_output=True,
        check=True,
    )
    assert "dormant" in result.stdout


def test_setup_render_service_runs_under_nounset_with_space_in_path(tmp_path):
    setup_source = (ROOT / "setup.sh").read_text()
    function_body = setup_source.split("render_service() {", 1)[1].split(
        "\n}\n\nstep", 1
    )[0]
    runner = tmp_path / "render-test.sh"
    runner.write_text(
        "set -u\n"
        "sudo() { \"$@\"; }\n"
        f"render_service() {{{function_body}\n}}\n"
        'render_service "$SOURCE" "$DESTINATION"\n'
    )
    destination = tmp_path / "rendered.service"
    env = os.environ | {
        "TEMP_ROOT": str(tmp_path),
        "PROJECT_DIR": "/home/pi/My Display",
        "APP_USER": "pi",
        "APP_GROUP": "spotify-display",
        "APP_HOME": "/home/pi",
        "DISPLAY_PORT": "5001",
        "SOURCE": str(ROOT / "services" / "spotify-display.service"),
        "DESTINATION": str(destination),
    }
    subprocess.run(["bash", str(runner)], env=env, check=True)
    rendered = destination.read_text()
    assert "@PROJECT_DIR@" not in rendered
    assert "@PROJECT_DIR_SYSTEMD@" not in rendered
    assert "WorkingDirectory=/home/pi/My\\x20Display" in rendered
    assert 'ExecStart="/home/pi/My Display/serve.sh"' in rendered
    assert "Environment=PORT=5001" in rendered


def test_renderer_escapes_single_path_directives_for_systemd(tmp_path):
    rendered_dir = tmp_path / "rendered"
    subprocess.run(
        [
            "python3",
            str(ROOT / "scripts" / "render_service_templates.py"),
            str(rendered_dir),
            "--app-user",
            "pi",
            "--app-group",
            "spotify-display",
            "--app-home",
            "/home/pi",
            "--project-dir",
            "/home/pi/My Display",
        ],
        check=True,
    )
    service = (rendered_dir / "spotify-display.service").read_text()
    path_unit = (rendered_dir / "spotify-wled.path").read_text()
    assert "WorkingDirectory=/home/pi/My\\x20Display" in service
    assert 'ExecStart="/home/pi/My Display/serve.sh"' in service
    assert "PathChanged=/home/pi/My\\x20Display/config.json" in path_unit


def test_graphical_launcher_waits_for_web_readiness_not_receiver_health():
    source = (ROOT / "display-launch.sh").read_text()
    assert '"${SPOTIFY_DISPLAY_URL}/api/info"' in source
    assert '"${SPOTIFY_DISPLAY_URL}/api/health"' not in source


def test_setup_requires_hashed_lockfile_for_dependencies():
    source = (ROOT / "setup.sh").read_text()
    assert "requirements.lock is missing" in source
    assert "--require-hashes" in source
    assert '-r "$PROJECT_DIR/requirements.lock"' in source
    assert "INSTALL_TEST_DEPS" in source
    assert "requirements-test.lock is missing" in source
    assert '-r "$PROJECT_DIR/requirements-test.lock"' in source
    assert "OS_PACKAGES+=(nodejs)" in source


def test_setup_scopes_touch_calibration_to_the_waveshare_touchscreen():
    source = (ROOT / "setup.sh").read_text()
    assert '180) TOUCH_CALIBRATION_MATRIX="-1 0 1 0 -1 1"' in source
    assert 'TOUCH_ROTATION must be 0, 90, 180 or 270' in source

    rule = source.split('UDEV_TOUCH_RULE=', 1)[1].split(
        'if command -v udevadm', 1
    )[0]
    assert 'SUBSYSTEM==\\"input\\"' in rule
    assert 'KERNEL==\\"event*\\"' in rule
    assert 'ATTRS{idVendor}==\\"0712\\"' in rule
    assert 'ATTRS{idProduct}==\\"000a\\"' in rule
    assert 'ENV{ID_INPUT_TOUCHSCREEN}==\\"1\\"' in rule
    assert 'ENV{LIBINPUT_CALIBRATION_MATRIX}' in rule
    assert '/etc/udev/rules.d/70-spotify-display-touch.rules' in rule


def test_setup_does_not_stop_live_legacy_services_before_cutover():
    source = (ROOT / "setup.sh").read_text()
    assert "disable --now raspotify.service" not in source
    assert "rm -f /etc/systemd/system/spotify-kiosk.service" not in source


def test_setup_staged_install_preserves_service_and_host_policy_state():
    source = (ROOT / "setup.sh").read_text()
    assert 'STAGED_INSTALL="${STAGED_INSTALL:-0}"' in source
    assert 'case "$STAGED_INSTALL" in 0|1)' in source
    assert "WLED_CONFIGURED_QUERY=" in source
    assert '.wled.devices // []' in source
    assert '.wled.host // ""' in source

    service_start = source.index(
        'if [ "$STAGED_INSTALL" = "1" ]; then\n'
        '    warn "Staged install: system service enable/disable state was preserved."'
    )
    service_end = source.index('\n\nstep "Installing graphical user service"', service_start)
    for mutation in (
        "sudo systemctl disable spotify-kiosk.service",
        "sudo systemctl disable raspotify.service",
        "sudo systemctl enable go-librespot",
        "sudo systemctl enable spotify-wled",
        "sudo systemctl enable spotify-buttons",
        "sudo systemctl disable spotify-buttons",
    ):
        mutation_index = source.index(mutation)
        assert service_start < mutation_index < service_end

    graphical = source.split('step "Installing graphical user service"', 1)[1].split(
        'step "Hardening Wi-Fi for unattended recovery"', 1
    )[0]
    assert (
        'if [ "$STAGED_INSTALL" = "1" ]; then\n'
        '    warn "Staged install: graphical-session service links were preserved."\n'
        "else\n"
        in graphical
    )
    assert 'USER_WANTS_DIR="$USER_SYSTEMD_DIR/default.target.wants"' in graphical
    assert 'rm -f \\\n        "$USER_WANTS_DIR/spotify-kiosk.service"' in graphical
    assert (
        '"$USER_SYSTEMD_DIR/graphical-session.target.wants/'
        'spotify-kiosk.service"'
        in graphical
    )
    assert 'ln -s "../$USER_DISPLAY_SERVICE"' in graphical
    assert '"$USER_WANTS_DIR/$USER_DISPLAY_SERVICE"' in graphical

    wifi = source.split('step "Hardening Wi-Fi for unattended recovery"', 1)[1].split(
        'step "Applying display power policy"', 1
    )[0]
    assert wifi.lstrip().startswith('if [ "$STAGED_INSTALL" = "1" ]; then')
    assert "harden-network.sh" in wifi

    display = source.split('step "Applying display power policy"', 1)[1]
    assert display.lstrip().startswith('if [ "$STAGED_INSTALL" = "1" ]; then')
    assert "raspi-config nonint do_blanking" in display
    assert "APPLY_LEGACY_HDMI_MODE" in display


def test_setup_only_configures_raspotify_when_fallback_is_requested():
    source = (ROOT / "setup.sh").read_text()
    config_guard = (
        'if [ "$INSTALL_RASPOTIFY_FALLBACK" = "1" ] '
        '&& id raspotify >/dev/null 2>&1; then'
    )
    config_start = source.index(config_guard)
    config_end = source.index('\n\nstep "Creating pinned Python environment"', config_start)
    config_block = source[config_start:config_end]

    assert source.count('/etc/raspotify/conf') == 1
    assert '/etc/raspotify/conf' in config_block
    assert 'sudo usermod -a -G "$APP_GROUP" raspotify' in source[:config_start]
    assert "any existing configuration was preserved" in config_block


def test_validation_does_not_lint_generated_virtualenv_scripts():
    source = (ROOT / "scripts" / "validate.sh").read_text()
    assert "-path './venv'" in source
    assert "-path './.venv'" in source


class FakeSocket:
    """Records packets in memory; these tests never send traffic to a light."""

    def __init__(self, fail_times=0):
        self.sent = []
        self.packets = []
        self._fail_times = fail_times
        self.blocking = True
        self.closed = False

    def setblocking(self, value):
        self.blocking = value

    def sendto(self, packet, dest):
        self.sent.append(dest)
        self.packets.append(packet)
        if len(self.sent) <= self._fail_times:
            raise OSError(101, "Network is unreachable")
        return len(packet)

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < deadline, "background resolver did not finish"
        threading.Event().wait(0.005)


@pytest.fixture
def cache_factory():
    caches = []

    def create(**kwargs):
        cache = wled_sync.HostAddressCache(**kwargs)
        caches.append(cache)
        return cache

    yield create
    for cache in caches:
        cache.close()


@pytest.fixture
def sender_factory():
    senders = []

    def create(**kwargs):
        kwargs.setdefault("sock", FakeSocket())
        sender = wled_sync.WledSender(**kwargs)
        senders.append(sender)
        return sender

    yield create
    for sender in senders:
        sender.close()


def test_named_hosts_resolve_once_not_per_datagram(cache_factory, sender_factory):
    lookups = []
    cache = cache_factory(resolver=lambda host: (lookups.append(host), "192.168.24.95")[1])
    sender = sender_factory(addresses=cache)
    assert cache.resolve("lamp.local") is None
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 1)
    for _ in range(50):
        assert sender.send("lamp.local", b"\x00\x01\x02", 2)
    assert lookups == ["lamp.local"]
    assert sender.sock.sent == [("192.168.24.95", wled_sync.WLED_UDP_PORT)] * 50
    assert sender.sock.blocking is False


@pytest.mark.parametrize("pixels", [1, 46, 162, 490])
def test_short_strips_keep_the_single_drgb_packet(sender_factory, pixels):
    sender = sender_factory()
    frame = bytes(range(256)) * 6
    frame = frame[:pixels * 3]
    assert sender.send("192.168.24.67", frame, 2)
    assert sender.sock.packets == [b"\x02\x02" + frame]


@pytest.mark.parametrize("pixels", [491, 978, 979, 2048])
def test_long_strips_are_split_into_indexed_packets(sender_factory, pixels):
    sender = sender_factory()
    frame = np.random.default_rng(1).integers(0, 256, pixels * 3, dtype=np.uint8).tobytes()
    assert sender.send("192.168.24.67", frame, 2)
    strip = bytearray(pixels * 3)
    for packet in sender.sock.packets:
        assert packet[:2] == b"\x04\x02"
        assert len(packet) <= 4 + 489 * 3
        start = int.from_bytes(packet[2:4], "big") * 3
        strip[start:start + len(packet) - 4] = packet[4:]
    assert bytes(strip) == frame
    assert sender.diagnostics()["udp_datagrams_queued"] == len(sender.sock.packets)


def test_literal_ip_hosts_are_never_resolved(cache_factory, sender_factory):
    def explode(host):
        pytest.fail(f"unexpected lookup for {host}")

    cache = cache_factory(resolver=explode)
    sender = sender_factory(addresses=cache)
    assert sender.send("192.168.24.67", b"\x00", 2)
    assert sender.sock.sent == [("192.168.24.67", wled_sync.WLED_UDP_PORT)]
    assert cache.diagnostics()["lookups_completed"] == 0


def test_slow_cold_lookup_cannot_stall_other_lights(cache_factory, sender_factory):
    entered, release = threading.Event(), threading.Event()

    def stalled(_host):
        entered.set()
        release.wait(5)
        return "192.168.24.95"

    cache = cache_factory(resolver=stalled)
    sender = sender_factory(addresses=cache)
    with ThreadPoolExecutor(max_workers=1) as caller:
        try:
            # A synchronous regression fails promptly instead of hanging the test.
            assert caller.submit(sender.send, "lamp.local", b"rgb", 2).result(timeout=1) is False
            assert entered.wait(1)
            for _ in range(60):
                assert sender.send("192.168.24.67", b"rgb", 2)
                assert caller.submit(sender.send, "lamp.local", b"rgb", 2).result(timeout=1) is False
            assert cache.diagnostics()["active_lookups"] == 1
            assert cache.diagnostics()["pending_lookups"] == 0
            assert len(sender.sock.sent) == 60
        finally:
            release.set()
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 1)
    assert sender.send("lamp.local", b"rgb", 2)


def test_slow_failed_refresh_keeps_frames_and_backoff_starts_after_completion(cache_factory, sender_factory):
    clock = FakeClock()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def resolve(_host):
        calls.append(clock.now)
        if len(calls) == 1:
            return "192.168.24.95"
        entered.set()
        release.wait(5)
        raise OSError("mDNS timeout")

    cache = cache_factory(resolver=resolve, clock=clock)
    sender = sender_factory(addresses=cache, clock=clock)
    cache.resolve("lamp.local")
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 1)
    clock.now += cache.TTL_SECONDS
    with ThreadPoolExecutor(max_workers=1) as caller:
        try:
            assert caller.submit(sender.send, "lamp.local", b"rgb", 2).result(timeout=1)
            assert entered.wait(1)
            # Simulate the measured five-second DNS outage, with both lights
            # still receiving frames throughout it.
            for _ in range(150):
                clock.now += 1 / 30
                assert sender.send("192.168.24.67", b"rgb", 2)
                assert sender.send("lamp.local", b"rgb", 2)
            assert len(calls) == 2
        finally:
            release.set()
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 2)
    diagnostics = cache.diagnostics()
    assert diagnostics["lookup_errors"] == 1
    assert diagnostics["last_lookup_duration_seconds"] == pytest.approx(5)
    assert diagnostics["hosts"][0]["refresh_in_seconds"] == cache.FAILURE_RETRY_SECONDS
    assert max(gap["max_gap_seconds"] for gap in sender.diagnostics()["udp_send_gaps"]) < .04
    clock.now += cache.FAILURE_RETRY_SECONDS - .1
    for _ in range(100):
        cache.invalidate("lamp.local")
        assert cache.resolve("lamp.local") == "192.168.24.95"
    assert cache.diagnostics()["lookups_completed"] == 2
    clock.now += .2
    assert cache.resolve("lamp.local") == "192.168.24.95"
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 3)


def test_send_failure_refreshes_address_without_frame_rate_dns_retries(cache_factory, sender_factory):
    clock, addresses = FakeClock(), ["192.168.24.95", "192.168.24.120"]
    calls = []

    def resolve(host):
        calls.append(host)
        return addresses[min(len(calls)-1, 1)]

    cache = cache_factory(resolver=resolve, clock=clock)
    cache.resolve("lamp.local")
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 1)
    sender = sender_factory(addresses=cache, clock=clock, sock=FakeSocket(fail_times=1))
    assert not sender.send("lamp.local", b"rgb", 2)
    assert sender.send("lamp.local", b"rgb", 2)
    assert calls == ["lamp.local"]
    clock.now += cache.FAILURE_RETRY_SECONDS
    sender.send("lamp.local", b"rgb", 2)
    wait_until(lambda: cache.diagnostics()["lookups_completed"] == 2)
    assert sender.send("lamp.local", b"rgb", 2)
    assert sender.sock.sent[-1][0] == "192.168.24.120"


def test_pending_dns_work_and_workers_remain_bounded(cache_factory):
    entered, release = threading.Event(), threading.Event()

    def stalled(_host):
        entered.set()
        release.wait(5)
        return "192.168.24.95"

    cache = cache_factory(resolver=stalled, worker_count=1, max_entries=4)
    try:
        cache.resolve("first.local")
        assert entered.wait(1)
        for index in range(100):
            cache.resolve(f"light-{index}.local")
        for _ in range(100):
            cache.invalidate("first.local")
            assert cache.resolve("first.local") is None
        status = cache.diagnostics()
        assert status["active_lookups"] == 1
        assert status["pending_lookups"] <= 3
        assert len(status["hosts"]) <= 4
        assert status["workers_alive"] == 1
    finally:
        release.set()


def test_sender_reports_timeout_gaps_but_not_intentional_idle(cache_factory, sender_factory):
    clock = FakeClock()
    sender = sender_factory(addresses=cache_factory(), clock=clock)
    assert sender.send("192.168.24.67", b"rgb", 2)
    clock.now += 5
    assert sender.send("192.168.24.67", b"rgb", 2)
    assert sender.diagnostics()["udp_send_gaps"][0]["timeout_gap_count"] == 1
    sender.reset_gap_tracking()
    clock.now += 60
    assert sender.send("192.168.24.67", b"rgb", 2)
    assert sender.diagnostics()["udp_send_gaps"][0]["timeout_gap_count"] == 1
    assert sender.diagnostics()["udp_send_gaps"][0]["max_gap_seconds"] == 5


@pytest.mark.parametrize("timeout,configured_fps,minimum", [(1, 1, 3), (2, 1, 2), (2, 30, 30), (10, 1, 1)])
def test_packet_cadence_keeps_three_heartbeats_inside_finite_timeout(timeout, configured_fps, minimum):
    config = {"play_fps": configured_fps, "pause_fps": configured_fps, "realtime_timeout_seconds": timeout}
    for playing in (True, False):
        assert wled_sync._render_fps(config, playing, 0, 0, 1) == minimum


def test_configured_timeout_cannot_latch_realtime_forever(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"wled": {"realtime_timeout_seconds": 255}}))
    monkeypatch.setattr(wled_sync, "CONFIG_FILE", str(path))
    assert wled_sync.load_config()["realtime_timeout_seconds"] == 254


def test_renderer_honors_the_launchers_config_path(tmp_path):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"wled": {"enabled": True}}))
    result = subprocess.run(
        [os.sys.executable, "-c", "import wled_sync; print(wled_sync.CONFIG_FILE); print(wled_sync.load_config()['enabled'])"],
        cwd=ROOT, env=os.environ | {"WLED_CONFIG_FILE": str(path)}, capture_output=True, text=True, check=True,
    )
    assert result.stdout.splitlines() == [str(path), "True"]


def test_mdns_device_names_are_accepted_in_config():
    """lamp.local must survive host validation and land in the device list."""
    devices = wled_sync._normalize_devices({
        "devices": [
            {"host": "192.168.24.67", "name": "fixture-light", "pixel_count": 46},
            {"host": "lamp.local", "name": "MUSHROOM", "pixel_count": 162},
        ]
    })
    assert [d["host"] for d in devices] == ["192.168.24.67", "lamp.local"]
    assert [d["pixel_count"] for d in devices] == [46, 162]


def run_watchdog(tmp_path, *, active=(), failed=(), marker=False, ticks=8,
                 dns_down=(), wifi_state="100 (connected)", gateway=True, session=True,
                 paired=True, web="answers", in_range=(), adapter=True, uptime=7200, **settings):
    """Run the real watchdog loop against stubbed system commands.

    dns_down lists the loop numbers (0 also covers the start-up probe) in which
    Spotify's hosts do not resolve; in_range lists the SSIDs the adapter can see.
    adapter=False makes the Wi-Fi adapter vanish after the first loop.
    """
    commands = tmp_path / "bin"
    commands.mkdir()
    calls, swap = tmp_path / "calls", tmp_path / "marker"
    calls.write_text("")
    if marker:
        swap.touch()
    stubs = {
        "ip": """
case "$*" in
  "route get"*) echo "1.1.1.1 dev wlan0";;
  "route show default") echo "default via 192.0.2.1 dev wlan0";;
  "-4 route show default dev wlan0") echo "default via 192.0.2.1 proto dhcp";;
esac""",
        "getent": f"""
case " {' '.join(map(str, dns_down))} " in
  *" $(wc -l < "{tmp_path}/ticks" | tr -d ' ') "*) exit 2;;
esac""",
        "ping": f"exit {0 if gateway else 1}",
        "nmcli": f"""
case "$*" in
  *"device status") [ {int(adapter)} = 1 ] || [ ! -s "{tmp_path}/ticks" ] && echo "wlan0:wifi";;
  "-g SSID device wifi list"*) printf '%s\\n' {' '.join(f"'{ssid}'" for ssid in in_range)};;
  "-g UUID,TYPE connection show") printf '%s\\n' "id-lan:802-3-ethernet" "id-wifi:802-11-wireless";;
  "-g 802-11-wireless.ssid connection show id-wifi") echo "Home net";;
  "-g GENERAL.STATE device show wlan0") echo "{wifi_state}";;
  *"device connect wlan0") echo "wifi connect" >> "{calls}";;
esac""",
        "ss": 'echo "users:((pid=42,fd=9))"' if session else "exit 0",
        "curl": "case \"$*\" in */api/info) exit %d;; esac"
                % {"answers": 0, "hangs": 28}[web],
        "pkill": f'echo "$*" >> "{tmp_path}/pkill"; exit 1',
        "timeout": 'shift; exec "$@"',
        "systemctl": f"""
case "$1" in
  is-active) case " {' '.join(active)} " in *" $3 "*) exit 0;; esac; exit 3;;
  is-failed) case " {' '.join(failed)} " in *" $3 "*) exit 0;; esac; exit 1;;
  show) echo 42;;
  list-unit-files) echo "$2 enabled";;
  start|restart|reset-failed) echo "$1 $2" >> "{calls}";;
  reboot) echo reboot >> "{calls}";;
esac""",
        "systemd-run": f'echo "reload ${{@: -1}}" >> "{calls}"',
        # Each tick is one loop; stop the script after the last of them.
        "sleep": f'echo x >> "{tmp_path}/ticks"; [ "$(wc -l < "{tmp_path}/ticks")" -lt {ticks} ] || kill "$PPID"',
    }
    (tmp_path / "ticks").write_text("")
    (tmp_path / "uptime").write_text(f"{uptime}.12 99.0\n")
    driver, module = tmp_path / "net/wlan0/device/driver", tmp_path / "brcmfmac"
    driver.mkdir(parents=True)
    module.mkdir()
    (driver / "module").symlink_to(module)
    # An unpaired go-librespot writes the same file with empty credentials.
    (tmp_path / "state.json").write_text(json.dumps({
        "device_id": "abc", "credentials": {"username": "", "data": "c2VjcmV0" if paired else None},
    }, indent=1))
    for name, body in stubs.items():
        (commands / name).write_text("#!/bin/bash\n" + body + "\n")
        (commands / name).chmod(0o755)
    subprocess.run(["bash", str(ROOT / "network_watchdog.sh")], timeout=30, capture_output=True,
                   env={"PATH": f"{commands}:/usr/bin:/bin", "SWAP_MARKER": str(swap),
                        "SPOTIFY_STATE_FILE": str(tmp_path / "playback.json"),
                        "RECEIVER_STATE_DIR": str(tmp_path),
                        "SYS_NET_DIR": str(tmp_path / "net"),
                        "UPTIME_FILE": str(tmp_path / "uptime")}
                   | {name: str(value) for name, value in settings.items()})
    return calls.read_text().split("\n")[:-1], swap.exists()


GO = "go-librespot.service"


def test_watchdog_revives_a_failed_receiver_once_per_backoff(tmp_path):
    calls, _ = run_watchdog(tmp_path, failed=[GO])
    assert calls == [f"reset-failed {GO}", f"start {GO}"]


def test_watchdog_finishes_an_abandoned_handover(tmp_path):
    calls, marker = run_watchdog(tmp_path, marker=True)
    assert f"start {GO}" in calls and not marker


def test_watchdog_leaves_deliberate_stops_and_the_fallback_alone(tmp_path):
    assert run_watchdog(tmp_path)[0] == []
    other = tmp_path / "fallback"
    other.mkdir()
    assert run_watchdog(other, active=["raspotify.service"], failed=[GO])[0] == []


DISPLAY = "spotify-display.service"


def test_receiver_nobody_has_paired_yet_is_not_restarted(tmp_path):
    assert run_watchdog(tmp_path, active=[GO], session=False, paired=False)[0] == []
    paired = tmp_path / "paired"
    paired.mkdir()
    assert run_watchdog(paired, active=[GO], session=False, ticks=5)[0] == [f"restart {GO}"]


def test_wifi_prompt_cleanup_uses_names_the_kernel_can_match(tmp_path):
    run_watchdog(tmp_path, active=[GO], dns_down=[0, 1], ticks=2, gateway=False,
                 wifi_state="30 (disconnected)", KIOSK_USER=os.environ.get("USER", "root"))
    patterns = [line.split() for line in (tmp_path / "pkill").read_text().splitlines()]
    assert {pattern[-1] for pattern in patterns} == {"nm-connection-editor"[:15], "nm-applet"}
    # Exact process names for one user only, never a command-line search.
    assert all(pattern[0] == "-u" and pattern[2] == "-x" and len(pattern) == 4 for pattern in patterns)


def test_watchdog_does_nothing_while_everything_is_healthy(tmp_path):
    assert run_watchdog(tmp_path, active=[GO, DISPLAY])[0] == []


def test_dns_outage_leaves_a_working_wifi_link_alone(tmp_path):
    calls, _ = run_watchdog(tmp_path, active=[GO], dns_down=range(20), ticks=12)
    assert calls == []


def test_disconnected_wifi_is_retried_on_every_failed_check(tmp_path):
    calls, _ = run_watchdog(tmp_path, active=[GO], dns_down=range(20), ticks=5,
                            wifi_state="30 (disconnected)", gateway=False)
    assert calls == ["wifi connect"] * 5


STUCK = {"active": [GO], "dns_down": range(40), "wifi_state": "30 (disconnected)", "gateway": False}


def test_wifi_that_cannot_join_a_visible_network_gets_its_driver_reloaded(tmp_path):
    calls, _ = run_watchdog(tmp_path, ticks=11, in_range=["Neighbour", "Home net"], **STUCK)
    retries = ["wifi connect"] * 4
    assert calls == [*retries, "reload brcmfmac", *retries, "reload brcmfmac", "wifi connect"]


@pytest.mark.parametrize("uptime,reboots", [(7200, 1), (600, 0)])
def test_wifi_that_stays_stuck_reboots_once_but_never_soon_after_boot(tmp_path, uptime, reboots):
    calls, _ = run_watchdog(tmp_path, ticks=9, in_range=["Home net"], uptime=uptime,
                            WIFI_RESET_SAMPLES=3, WIFI_REBOOT_SAMPLES=7, **STUCK)
    assert calls.count("reboot") == reboots
    assert calls.count("reload brcmfmac") >= 2


@pytest.mark.parametrize("in_range", [[], ["Home net 5G"]])
def test_router_outage_never_reloads_the_driver_or_reboots(tmp_path, in_range):
    calls, _ = run_watchdog(tmp_path, ticks=30, in_range=in_range, **STUCK)
    assert calls == ["wifi connect"] * 30


def test_wifi_adapter_that_vanishes_is_reloaded(tmp_path):
    calls, _ = run_watchdog(tmp_path, ticks=7, adapter=False, **STUCK)
    assert calls == ["wifi connect", "reload brcmfmac"]


def test_associated_wifi_with_a_silent_gateway_is_reconnected_with_backoff(tmp_path):
    calls, _ = run_watchdog(tmp_path, active=[GO], dns_down=range(20), ticks=2, gateway=False)
    assert calls == []
    sustained = tmp_path / "sustained"
    sustained.mkdir()
    calls, _ = run_watchdog(sustained, active=[GO], dns_down=range(20), ticks=12, gateway=False)
    assert calls == ["wifi connect"]


def test_receiver_that_kept_its_session_survives_a_dns_outage(tmp_path):
    calls, _ = run_watchdog(tmp_path, active=[GO], dns_down=[1, 2, 3], ticks=14)
    assert calls == []


def test_receiver_without_a_session_restarts_after_the_outage_grace(tmp_path):
    # Recovery is confirmed in loop 5; two more checks of grace follow it.
    for ticks, expected in ((7, []), (8, [f"restart {GO}"])):
        case = tmp_path / str(ticks)
        case.mkdir()
        calls, _ = run_watchdog(case, active=[GO], dns_down=[1, 2, 3], ticks=ticks, session=False)
        assert calls == expected


def test_hung_web_server_is_restarted_once_per_interval(tmp_path):
    calls, _ = run_watchdog(tmp_path, active=[GO, DISPLAY], web="hangs", ticks=4,
                            WEB_HANG_SAMPLES=4)
    assert calls == []
    sustained = tmp_path / "sustained"
    sustained.mkdir()
    calls, _ = run_watchdog(sustained, active=[GO, DISPLAY], web="hangs", ticks=12,
                            WEB_HANG_SAMPLES=4)
    assert calls == [f"restart {DISPLAY}"]


def test_stopped_web_server_is_never_started(tmp_path):
    assert run_watchdog(tmp_path, active=[GO], web="hangs", ticks=12,
                        WEB_HANG_SAMPLES=4)[0] == []


@pytest.mark.parametrize("backend", [
    "raise OSError(30, 'Read-only file system')",
    """
BCM = IN = PUD_UP = FALLING = 0
setwarnings = setmode = cleanup = lambda *_: None

def setup(*_args, **_kwargs):
    raise OSError(30, 'Read-only file system')
""",
], ids=["on import", "on setup"])
def test_button_service_reports_an_unwritable_gpio_pipe(tmp_path, backend):
    (tmp_path / "RPi").mkdir()
    (tmp_path / "RPi" / "__init__.py").write_text("")
    (tmp_path / "RPi" / "GPIO.py").write_text(backend)
    result = subprocess.run([os.sys.executable, str(ROOT / "gpio_buttons.py")], text=True,
                            capture_output=True, env=os.environ | {"PYTHONPATH": str(tmp_path)})
    assert result.returncode == 1
    assert "Read-only file system" in result.stderr
    assert "Traceback" not in result.stderr


def _hue(monkeypatch, datagrams, light=36):
    class FakeSocket:
        def __init__(self, *_args):
            self.waiting = list(datagrams)

        def setblocking(self, _flag):
            pass

        def bind(self, _address):
            pass

        def close(self):
            pass

        def recvfrom(self, _size):
            if not self.waiting:
                raise BlockingIOError
            return self.waiting.pop(0)

    monkeypatch.setattr(wled_sync.socket, "socket", FakeSocket)
    return wled_sync.HueFollow("Lamp.local", "192.0.2.9", light)


def test_hue_follow_is_off_without_settings():
    hue = wled_sync.HueFollow("", "", 0)
    assert hue.sock is None and hue.poll(1.0) is None


def test_hue_follow_accepts_only_its_light_from_its_sender_and_expires(monkeypatch):
    pack = wled_sync.HueFollow.PACKET.pack
    good = (pack(b"HUE1", 36, 200, 100, 0, 255), ("192.0.2.9", 5000))
    hue = _hue(monkeypatch, [
        (pack(b"HUE1", 36, 1, 1, 1, 255), ("192.0.2.66", 5000)),
        (pack(b"HUE1", 7, 2, 2, 2, 255), ("192.0.2.9", 5000)),
        (b"junk", ("192.0.2.9", 5000)), good,
    ])
    assert hue.poll(10.0) == (200, 100, 0)
    assert hue.poll(10.0 + hue.MAX_AGE + 1) is None
    hue.sock.waiting = [good, (pack(b"HUE0", 36, 0, 0, 0, 0), ("192.0.2.9", 5000))]
    assert hue.poll(30.0) is None


def test_hue_follow_colours_only_the_chosen_strip(monkeypatch):
    hue = _hue(monkeypatch, [])
    lamp = {"host": "lamp.local", "gamma": 1.0, "brightness": 0.5, "pixel_count": 2}
    other = {**lamp, "host": "192.0.2.5"}
    assert hue.frame(lamp, (200, 100, 0), True) == bytes((100, 50, 0)) * 2
    assert hue.frame(other, (200, 100, 0), True) is None
    assert hue.frame(lamp, (200, 100, 0), False) is None
    sent = []
    sender = types.SimpleNamespace(send=lambda *args: sent.append(args) or True)
    config = {"devices": [other, lamp], "realtime_timeout_seconds": 2}
    assert wled_sync._send_idle_hue(sender, config, hue, (200, 100, 0), False) is False
    assert wled_sync._send_idle_hue(sender, config, hue, (200, 100, 0), True) is True
    assert [call[0] for call in sent] == ["lamp.local"]
