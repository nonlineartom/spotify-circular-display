#!/usr/bin/env bash
# Graphical-session launcher for Chromium (default), the pygame fallback, or
# Interdimensional Radio, which borrows the screen until it is closed.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
MODE="${1:-chromium}"
DISPLAY_PORT="${DISPLAY_PORT:-${PORT:-5000}}"
SPOTIFY_DISPLAY_URL="${SPOTIFY_DISPLAY_URL:-http://127.0.0.1:${DISPLAY_PORT}}"
export SPOTIFY_DISPLAY_URL
RADIO_VOLUME_FILE="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/spotify-radio-volume"

if [ "$MODE" = "radio-finished" ]; then
    systemctl --user start --no-block spotify-kiosk.service
    if read -r _ previous_volume _ 2>/dev/null <"$RADIO_VOLUME_FILE"; then
        wpctl set-volume @DEFAULT_AUDIO_SINK@ "$previous_volume" || true
        rm -f "$RADIO_VOLUME_FILE"
    fi
    # The server resumes Spotify if the radio had interrupted it.
    curl --silent --max-time 3 --request POST \
        "${SPOTIFY_DISPLAY_URL}/api/radio/finished" >/dev/null || true
    exit 0
fi

for _attempt in $(seq 1 90); do
    if curl --silent --fail --max-time 1 \
            "${SPOTIFY_DISPLAY_URL}/api/info" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
if ! curl --silent --fail --max-time 2 \
        "${SPOTIFY_DISPLAY_URL}/api/info" >/dev/null 2>&1; then
    echo "display-launch: web server did not become ready" >&2
    exit 1
fi

XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export XDG_RUNTIME_DIR
if [ -z "${WAYLAND_DISPLAY:-}" ]; then
    for socket_path in "$XDG_RUNTIME_DIR"/wayland-*; do
        if [ -S "$socket_path" ]; then
            WAYLAND_DISPLAY="$(basename "$socket_path")"
            export WAYLAND_DISPLAY
            break
        fi
    done
fi

if [ "$MODE" = "pygame" ]; then
    if [ -z "${WAYLAND_DISPLAY:-}" ] && [ -z "${DISPLAY:-}" ]; then
        echo "display-launch: no active Wayland or X11 graphical session" >&2
        exit 1
    fi
    exec "$PROJECT_DIR/venv/bin/python" "$PROJECT_DIR/display.py"
fi
if [ "$MODE" != "chromium" ] && [ "$MODE" != "radio" ]; then
    echo "display-launch: expected chromium, pygame or radio, got '$MODE'" >&2
    exit 2
fi

CHROMIUM=""
for candidate in chromium chromium-browser; do
    if command -v "$candidate" >/dev/null 2>&1; then
        CHROMIUM="$(command -v "$candidate")"
        break
    fi
done
if [ -z "$CHROMIUM" ]; then
    echo "display-launch: Chromium is not installed" >&2
    exit 1
fi

OZONE_ARGS=()
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]; then
    OZONE_ARGS+=(--ozone-platform=wayland)
elif [ -z "${DISPLAY:-}" ]; then
    echo "display-launch: no active Wayland or X11 graphical session" >&2
    exit 1
fi

DISABLED_FEATURES=TranslateUI
if [ "$MODE" = "radio" ]; then
    # Suno lists cameras, which makes the desktop ask for camera access on top
    # of the radio unless Chromium leaves PipeWire cameras alone.
    DISABLED_FEATURES+=,WebRtcPipeWireCamera
    RADIO_URL="$(jq -r '.radio.playlist_url // empty' "$PROJECT_DIR/config.json")"
    if [ -z "$RADIO_URL" ]; then
        echo "display-launch: radio.playlist_url is not set in config.json" >&2
        exit 1
    fi
    # Spotify sets its own level in software, so match it and leave the sound
    # server at full scale until the radio closes.
    RADIO_VOLUME="$(curl --silent --max-time 2 http://127.0.0.1:3678/status \
        | jq -r '(.volume * 100 / .volume_steps) | round' 2>/dev/null || true)"
    [[ "$RADIO_VOLUME" =~ ^[0-9]+$ ]] || RADIO_VOLUME=50
    wpctl get-volume @DEFAULT_AUDIO_SINK@ >"$RADIO_VOLUME_FILE" || true
    wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0 || true
    MODE_ARGS=(
        # A profile of its own, not incognito, so the Suno sign-in is kept.
        --user-data-dir="${HOME}/.config/spotify-radio-chromium"
        --load-extension="$PROJECT_DIR/radio"
        --autoplay-policy=no-user-gesture-required
        --enable-wayland-ime
        --js-flags=--max-old-space-size=256
        "${RADIO_URL}#radio-volume=${RADIO_VOLUME}"
    )
else
    MODE_ARGS=(--incognito --js-flags=--max-old-space-size=192 "$SPOTIFY_DISPLAY_URL")
fi

exec "$CHROMIUM" \
    --no-first-run \
    --noerrdialogs \
    --disable-infobars \
    --disable-session-crashed-bubble \
    --disable-restore-session-state \
    --disable-pinch \
    --kiosk \
    --disable-translate \
    --disable-features="$DISABLED_FEATURES" \
    --password-store=basic \
    --overscroll-history-navigation=0 \
    --disk-cache-size=48000000 \
    --enable-gpu-rasterization \
    --ignore-gpu-blocklist \
    --disable-background-networking \
    --no-pings \
    --window-size=1080,1080 \
    --window-position=0,0 \
    "${OZONE_ARGS[@]}" \
    "${MODE_ARGS[@]}"
