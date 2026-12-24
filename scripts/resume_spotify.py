#!/usr/bin/env python3
"""Explicit voice handover: restore the household receiver, then transfer.

Run as the appliance user, which owns receiver state and can restart its unit.
Credentials stay in an operator-provisioned file outside the release checkout.
No background account switching and no new playlist/track is started.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

RECEIVER = "http://127.0.0.1:3678/status"
DISPLAY = "http://127.0.0.1:5000"
# network_watchdog.sh restarts a stopped receiver while this file exists.
SWAP_MARKER = Path("/run/spotify-display/receiver-handover")


def request_json(url, method="GET", timeout=3):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
        return json.loads(body) if body else {}


def receiver_username():
    try:
        return request_json(RECEIVER).get("username")
    except (OSError, ValueError):
        return None


def atomic_json(path, data):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".voice-state-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def receiver_service(action):
    # The unit allows 15 s before SIGKILL; leave room for a swapping Pi.
    subprocess.run(["sudo", "-n", "systemctl", action, "go-librespot.service"],
                   check=True, timeout=40, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


class TransferRefused(RuntimeError):
    """The display definitely did not move playback, so undoing is safe."""


class Interrupted(RuntimeError):
    """A termination signal arrived; unwind so the receiver is restarted."""


def _interrupt(_signum, _frame):
    raise Interrupted("Spotify handover was interrupted")


def _set_signals(handler):
    for name in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(name, handler)


def _mark_swap(active):
    """Tell the network watchdog that a stopped receiver is not deliberate."""
    try:
        if active:
            SWAP_MARKER.touch(mode=0o600)
        elif SWAP_MARKER.exists():
            SWAP_MARKER.unlink()
    except OSError:
        pass  # /run is absent off the appliance; the rollback still applies


def _roll_back(state_path, original):
    """Put the previous login back and, whatever else fails, start the unit."""
    _set_signals(signal.SIG_IGN)
    try:
        if original is not None:
            try:
                receiver_service("stop")
            except (OSError, subprocess.SubprocessError):
                pass  # still restore the file; the start below matters most
            atomic_json(state_path, original)
    finally:
        try:
            # Repeated failed handovers can exhaust the unit's start limit.
            receiver_service("reset-failed")
        except (OSError, subprocess.SubprocessError):
            pass
        for attempt in range(3):
            try:
                receiver_service("start")
                _mark_swap(False)
                break
            except (OSError, subprocess.SubprocessError):
                if attempt == 2:
                    raise  # the marker stays, so the watchdog keeps trying
                time.sleep(2)


def restore_receiver(config_path, transfer=lambda: {"status": "ok"}):
    """Log the household account in if needed, then run `transfer`.

    The previous listener's login is restored if anything fails before
    Spotify can have moved playback.
    """
    config = json.loads(config_path.read_text())
    settings = config.get("spotify_handover") or {}
    profile = config.get("spotify_profiles", {}).get("profiles", {}).get(settings.get("account_id"))
    if not profile or profile.get("kind") not in ("household", "owner"):
        raise RuntimeError("Configure a linked household account for Spotify handover first")
    credentials_path = Path(settings["receiver_credentials_file"])
    credentials = json.loads(credentials_path.read_text())
    username = credentials.get("username")
    if not username or not credentials.get("data") or username not in profile.get("receiver_aliases", []):
        raise RuntimeError("Saved receiver login does not match the configured household account")
    # Serialize simultaneous voice requests and preserve last guest credentials
    # for rollback. Only the credentials field changes: device ID/volume survive.
    lock_path = credentials_path.with_suffix(".lock")
    with open(lock_path, "a") as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if receiver_username() == username:
            return transfer()
        state_path = config_path.parent / "go-librespot" / "state.json"
        original = None
        try:
            _mark_swap(True)
            receiver_service("stop")
            original = json.loads(state_path.read_text())
            atomic_json(credentials_path.with_suffix(".previous-state.json"), original)
            atomic_json(state_path, {**original, "credentials": credentials})
            receiver_service("start")
            _mark_swap(False)
            for _ in range(20):
                if receiver_username() == username:
                    return transfer()
                time.sleep(0.5)
            raise RuntimeError("Saved Spotify receiver login could not reconnect; select Pi Display once in Spotify")
        except BaseException:
            _roll_back(state_path, original)
            raise


def _error_body(error):
    try:
        body = json.loads(error.read())
    except (OSError, ValueError):
        body = None
    return body if isinstance(body, dict) and body.get("error") else {"error": "Spotify handover failed"}


def check_transfer_is_possible():
    """Fail before touching the receiver if the household link cannot work."""
    try:
        request_json(DISPLAY + "/api/playback/transfer/preflight", "POST", 15)
    except urllib.error.HTTPError as error:
        raise RuntimeError(_error_body(error)["error"]) from None


def transfer_playback():
    try:
        # Covers the server's device-registration retries and confirmation.
        return request_json(DISPLAY + "/api/playback/transfer", "POST", 75)
    except urllib.error.HTTPError as error:
        result = _error_body(error)
        # Client errors never reached Spotify; otherwise trust only an
        # explicit answer, because music may already be starting here.
        if error.code < 500 or result.get("accepted") is False:
            raise TransferRefused(result["error"]) from None
        return result
    except TimeoutError:
        return {"error": "Spotify handover was not confirmed; try again"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    _set_signals(_interrupt)
    try:
        check_transfer_is_possible()
        result = restore_receiver(args.config, transfer_playback)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError,
            subprocess.SubprocessError) as error:
        # No credential values or upstream response bodies in process logs.
        result = {"error": str(error) if isinstance(error, RuntimeError) else "Spotify receiver handover is unavailable"}
    print(json.dumps(result))
    return 0 if result.get("status") == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
