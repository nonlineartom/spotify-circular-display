"""Run the real installer in a sandbox: stubbed tools, redirected system paths."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="setup.sh needs jq")

STUBS = {
    # System paths land in the sandbox; the target user and group are not real.
    "sudo": r'''
while :; do case "$1" in -u) shift 2;; *=*) shift;; *) break;; esac; done
args=()
for arg in "$@"; do
  case "$arg" in /etc/*|/usr/local/*) arg="$FAKE_ROOT$arg";; esac
  args+=("$arg")
done
exec "${args[@]}"''',
    "install": r'''
args=()
while [ "$#" -gt 0 ]; do
  case "$1" in -o|-g) shift 2;; *) args+=("$1"); shift;; esac
done
exec /usr/bin/install "${args[@]}"''',
    "getent": r'''
[ "$1 $2" = "passwd pi" ] && echo "pi:x:1000:1000::$FAKE_ROOT/home/pi:/bin/bash"''',
    "id": r'''case "$*" in "-gn pi") echo pi;; "-u pi") echo 1000;; *) exit 1;; esac''',
    "uname": "echo aarch64",
    "sed": r'''
case "${@: -1}" in /etc/*) exec /usr/bin/env -i PATH=/usr/bin:/bin sed "${@:1:$#-1}" "$FAKE_ROOT${@: -1}";; esac
PATH=/usr/bin:/bin exec sed "$@"''',
    "curl": r'''
out="${@: -1}"
case "$out" in
  *.tar.gz) cd "$(dirname "$out")" && echo candidate > go-librespot-bin \
      && mkdir -p pack && mv go-librespot-bin pack/go-librespot \
      && tar -czf "$out" -C pack go-librespot;;
  *) : > "$out";;
esac''',
    "python3": r'''
[ "$1" = -V ] && echo "Python 3.13.0"
if [ "$2" = venv ]; then mkdir -p "$3/bin"; cp "$FAKE_ROOT/venv-python" "$3/bin/python"; fi''',
    "sha256sum": r'''case "$*" in *--check*) exit 0;; esac; cksum''',
    "systemctl": 'echo "$*" >> "$FAKE_ROOT/systemctl"',
}
for _name in ("apt-get", "apt-cache", "groupadd", "usermod", "chown", "udevadm",
              "systemd-tmpfiles", "raspi-config", "nmcli"):
    STUBS[_name] = "exit 0"


class Appliance:
    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        self.units = self.root / "etc/systemd/system"
        self.user_units = self.root / "home/pi/.config/systemd/user"
        self.binary = self.root / "usr/local/bin/go-librespot"
        self.data = tmp_path / "kept data"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            (self.bin / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.bin / name).chmod(0o755)
        for directory in (self.units, self.user_units, self.binary.parent, self.root / "etc/tmpfiles.d"):
            directory.mkdir(parents=True)
        self.tmp_path = tmp_path
        # Stands in for pip: the locked install provides waitress-serve.
        (self.root / "venv-python").write_text('''#!/bin/bash
case "$*" in *requirements.lock*)
  [ -z "${PIP_FAILS:-}" ] || exit 1
  echo built >> "$FAKE_ROOT/builds"; touch "$(dirname "$0")/waitress-serve"; chmod +x "$(dirname "$0")/waitress-serve";;
esac
''')
        (self.root / "venv-python").chmod(0o755)

    def release(self, name="release"):
        project = self.tmp_path / name
        project.mkdir()
        for item in ("services", "tmpfiles.d", "data", "go-librespot"):
            shutil.copytree(ROOT / item, project / item)
        (project / "data" / "vinyls.json").unlink(missing_ok=True)
        for item in ("setup.sh", "serve.sh", "display-launch.sh", "wled-launch.sh", "onevent.sh",
                     "network_watchdog.sh", "requirements.lock", "idle_playlists.example.json"):
            shutil.copy(ROOT / item, project / item)
        (project / "harden-network.sh").write_text("exit 0\n")
        (project / "config.json").write_text('{"client_id": "a", "client_secret": "b"}')
        return project

    def setup(self, project, **options):
        controllers = self.tmp_path / "controllers"
        if not controllers.exists():
            controllers.write_text("cpuset cpu io memory pids\n")
        result = subprocess.run(
            ["bash", str(project / "setup.sh")], text=True, capture_output=True, timeout=50,
            env={"PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "FAKE_ROOT": str(self.root),
                 "USER": "pi", "APP_USER": "pi", "CGROUP_CONTROLLERS": str(controllers),
                 "TMPDIR": str(self.tmp_path)} | options)
        self.output = result.stdout + result.stderr
        return result.returncode

    def systemctl(self):
        log = self.root / "systemctl"
        return log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def appliance(tmp_path):
    return Appliance(tmp_path)


def test_plain_install_enables_wled_before_lights_are_configured(appliance):
    project = appliance.release()
    assert appliance.setup(project) == 0, appliance.output
    assert appliance.binary.read_text() == "candidate\n"
    assert (appliance.units / "spotify-display.service").exists()
    assert (appliance.user_units / "spotify-kiosk.service").exists()
    assert "daemon-reload" in appliance.systemctl()
    assert "enable spotify-wled" in appliance.systemctl()
    # Without DATA_DIR nothing about the data location changes.
    assert not (appliance.units / "spotify-display.service.d").exists()
    assert not (project / "idle_playlists.json").is_symlink()
    assert "memory controller" not in appliance.output


def test_staged_install_leaves_the_live_release_untouched(appliance):
    live = [appliance.binary, appliance.units / "go-librespot.service",
            appliance.units / "spotify-display.service",
            appliance.user_units / "spotify-kiosk.service"]
    for path in live:
        path.write_text("live")
    project = appliance.release()
    assert appliance.setup(project, STAGED_INSTALL="1", DATA_DIR=str(appliance.data)) == 0, appliance.output
    assert [path.read_text() for path in live] == ["live"] * 4
    assert not (appliance.root / "etc/tmpfiles.d/spotify-display.conf").exists()
    assert not (appliance.units / "spotify-display.service.d").exists()
    assert appliance.systemctl() == []

    stage = project / "build/staged-install"
    assert (stage / "bin/go-librespot").read_text() == "candidate\n"
    assert str(project) in (stage / "system/go-librespot.service").read_text()
    assert (stage / "system/spotify-wled.path").exists()
    assert (stage / "system/spotify-display.service.d/data-dir.conf").exists()
    assert (stage / "tmpfiles.d/spotify-display.conf").exists()
    assert (stage / "user/spotify-kiosk.service").exists()
    assert str(stage) in appliance.output


def test_data_directory_is_seeded_once_and_kept_by_the_next_release(appliance):
    first = appliance.release("first")
    (first / "data/vinyls.json").write_text("records")
    (first / "idle_playlists.json").write_text("my picks")
    assert appliance.setup(first, DATA_DIR=str(appliance.data)) == 0, appliance.output
    assert not (appliance.data / "vinyls.json").exists()  # copied when the server restarts
    assert (first / "idle_playlists.json").read_text() == "my picks"

    dropin = (appliance.units / "spotify-display.service.d/data-dir.conf").read_text()
    assert f'Environment="SPOTIFY_DISPLAY_VINYLS={appliance.data}/vinyls.json"' in dropin
    assert f'ReadWritePaths="-{appliance.data}"' in dropin
    copy = dropin.split("ExecStartPre=-", 1)[1].splitlines()[0]
    subprocess.run(shlex.split(copy), cwd=first)
    assert (appliance.data / "vinyls.json").read_text() == "records"

    (appliance.data / "vinyls.json").write_text("records and more")
    second = appliance.release("second")
    (second / "data/vinyls.json").write_text("stale")
    assert appliance.setup(second) == 0, appliance.output
    subprocess.run(shlex.split(copy), cwd=second)
    assert (appliance.data / "vinyls.json").read_text() == "records and more"
    assert (second / "idle_playlists.json").read_text() == "my picks"
    assert (appliance.units / "spotify-display.service.d/data-dir.conf").read_text() == dropin


def test_data_directory_never_discards_differing_house_picks(appliance):
    appliance.data.mkdir()
    (appliance.data / "idle_playlists.json").write_text("kept")
    project = appliance.release()
    (project / "idle_playlists.json").write_text("other")
    assert appliance.setup(project, DATA_DIR=str(appliance.data)) == 0, appliance.output
    assert (project / "idle_playlists.json").read_text() == "kept"
    assert [path.read_text() for path in appliance.data.glob("*.replaced-*")] == ["other"]


@pytest.mark.parametrize("data_dir", ["relative", "/home/pi/%h", "{project}/data"])
def test_unusable_data_directories_are_refused(appliance, data_dir):
    project = appliance.release()
    assert appliance.setup(project, DATA_DIR=data_dir.format(project=project)) != 0
    assert "DATA_DIR" in appliance.output
    assert appliance.systemctl() == []


def test_disabled_memory_controller_is_explained(appliance):
    (appliance.tmp_path / "controllers").write_text("cpuset cpu io pids\n")
    assert appliance.setup(appliance.release()) == 0, appliance.output
    assert "cgroup_enable=memory" in appliance.output
    assert "/boot/firmware/cmdline.txt" in appliance.output


def test_unchanged_environment_is_reused(appliance):
    project = appliance.release()
    for _ in range(2):
        assert appliance.setup(project) == 0, appliance.output
    assert (appliance.root / "builds").read_text() == "built\n"
    with (project / "requirements.lock").open("a") as lock:
        lock.write("# newer\n")
    before = os.readlink(project / "venv")
    assert appliance.setup(project) == 0, appliance.output
    assert os.readlink(project / "venv") != before
    # The running server keeps the environment it was started from.
    assert (project / before / "bin/waitress-serve").exists()


@pytest.mark.parametrize("legacy", [True, False])
def test_failed_dependency_install_keeps_the_live_environment(appliance, legacy):
    project = appliance.release()
    if legacy:
        (project / "venv/bin").mkdir(parents=True)
        (project / "venv/bin/waitress-serve").write_text("live")
    else:
        assert appliance.setup(project) == 0, appliance.output
        (project / "venv/bin/waitress-serve").write_text("live")
        (project / "requirements.lock").write_text("changed")
    assert appliance.setup(project, PIP_FAILS="1") != 0
    assert (project / "venv/bin/waitress-serve").read_text() == "live"
    assert len(list((project / ".venv").glob("pi-*"))) == (0 if legacy else 1)

    assert appliance.setup(project) == 0, appliance.output
    assert (project / "venv").is_symlink()
    assert os.access(project / "venv/bin/waitress-serve", os.X_OK)
    assert not (project / ".venv/replaced").exists()


def test_options_are_remembered_until_changed(appliance):
    def installed():
        display = (appliance.units / "spotify-display.service").read_text()
        touch = (appliance.root / "etc/udev/rules.d/70-spotify-display-touch.rules").read_text()
        return ("DISPLAY_PORT=5050" in display, "0 -1 1 1 0 0" in touch,
                (appliance.user_units / "default.target.wants/spotify-pygame.service").is_symlink(),
                [line for line in appliance.systemctl() if "spotify-buttons" in line][-1])

    assert appliance.setup(appliance.release("first"), DISPLAY_PORT="5050", TOUCH_ROTATION="90",
                           DISPLAY_BACKEND="pygame", ENABLE_GPIO_BUTTONS="1") == 0, appliance.output
    chosen = (True, True, True, "enable spotify-buttons")
    assert installed() == chosen
    assert appliance.setup(appliance.release("second")) == 0, appliance.output
    assert installed() == chosen
    assert "Changing remembered options" not in appliance.output

    assert appliance.setup(appliance.release("third"), DISPLAY_PORT="5000") == 0, appliance.output
    assert installed() == (False, True, True, "enable spotify-buttons")
    assert "DISPLAY_PORT (5050 -> 5000)" in appliance.output


def test_staged_options_are_not_remembered_before_cutover(appliance):
    project = appliance.release()
    assert appliance.setup(project, STAGED_INSTALL="1", DISPLAY_PORT="5050") == 0, appliance.output
    assert not (appliance.root / "etc/spotify-display").exists()
    assert "DISPLAY_PORT=5050" in (project / "build/staged-install/install.env").read_text()
