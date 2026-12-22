#!/usr/bin/env bash
# Debounced network-transition recovery for the Spotify receiver.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CHECK_INTERVAL="${CHECK_INTERVAL:-20}"
TRANSITION_SAMPLES="${TRANSITION_SAMPLES:-2}"
ROUTE_TARGET="${ROUTE_TARGET:-1.1.1.1}"
KIOSK_USER="${KIOSK_USER:-${SUDO_USER:-admin}}"
export SPOTIFY_STATE_FILE="${SPOTIFY_STATE_FILE:-/run/spotify-display/spotify-state.json}"

# Present only while scripts/resume_spotify.py has the receiver stopped.
SWAP_MARKER="${SWAP_MARKER:-/run/spotify-display/receiver-handover}"

log() {
    echo "spotify-network-watchdog: $*"
}

has_network() {
    # A route alone is not reachability: a router reboot can leave the default
    # route intact while DNS/uplink stay dead for hours (seen 2026-07-19,
    # 03:02-10:03), so probe name resolution the receiver actually depends on.
    ip route get "$ROUTE_TARGET" 2>/dev/null | grep -qE 'dev [^ ]+' || return 1
    local host
    for host in apresolve.spotify.com accounts.spotify.com; do
        if timeout 4 getent hosts "$host" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

receiver_pid() {
    local pid
    pid="$(systemctl show go-librespot.service -p MainPID --value 2>/dev/null)"
    [ -n "$pid" ] && [ "$pid" != "0" ] || return 1
    printf '%s' "$pid"
}

receiver_has_session() {
    # go-librespot keeps a dealer websocket (443) or AP link (4070) open while
    # registered with Spotify Connect. After a long outage it gives up
    # reconnecting permanently ("failed reconnecting accesspoint") yet stays
    # running with a live local API — sockets are the only honest signal.
    local pid
    pid="$(receiver_pid)" || return 1
    ss -Htnp state established '( dport = :443 or dport = :4070 )' 2>/dev/null \
        | grep -q "pid=$pid,"
}

wifi_device() {
    command -v nmcli >/dev/null 2>&1 || return 1
    local route_device
    route_device="$(ip route show default 2>/dev/null | awk '{print $5; exit}')"
    if [ -n "$route_device" ] \
            && nmcli -t -f DEVICE,TYPE device status 2>/dev/null \
                | awk -F: -v device="$route_device" \
                    '$1 == device && $2 == "wifi" {found=1} END {exit !found}'; then
        printf '%s' "$route_device"
        return 0
    fi
    nmcli -t -f DEVICE,TYPE device status 2>/dev/null \
        | awk -F: '$2 == "wifi" {print $1; exit}'
}

clear_user_wifi_prompts() {
    local uid
    uid="$(id -u "$KIOSK_USER" 2>/dev/null || true)"
    [ -n "$uid" ] || return 0
    # Scope cleanup to the kiosk user and known NetworkManager UI processes.
    pkill -u "$uid" -x nm-connection-editor 2>/dev/null || true
    pkill -u "$uid" -x nm-applet 2>/dev/null || true
}

reconnect_wifi() {
    command -v nmcli >/dev/null 2>&1 || return 0
    local device
    device="$(wifi_device || true)"
    [ -n "$device" ] || return 0
    clear_user_wifi_prompts
    nmcli -w 12 device connect "$device" >/dev/null 2>&1 || true
}

receiver_is_down() {
    # An inactive unit may be deliberate maintenance. Only a failed one (for
    # example, start limit reached) or an unfinished voice handover is ours to
    # revive, and never while the legacy fallback owns the speaker.
    systemctl is-active --quiet raspotify.service && return 1
    systemctl is-active --quiet go-librespot.service && return 1
    systemctl is-failed --quiet go-librespot.service || [ -e "$SWAP_MARKER" ]
}

mark_display_idle() {
    PLAYER_EVENT=network_down TRACK_ID='' DURATION_MS='' POSITION_MS='' VOLUME='' \
        timeout 15 "$SCRIPT_DIR/onevent.sh" \
        || log "warning: could not publish network-down playback state"
}

go_librespot_healthy() {
    systemctl is-active --quiet go-librespot.service \
        && curl --silent --show-error --fail --max-time 2 \
            http://127.0.0.1:3678/status >/dev/null 2>&1
}

recover_receiver() {
    if systemctl list-unit-files go-librespot.service --no-legend 2>/dev/null \
            | grep -q '^go-librespot.service'; then
        log "network recovered; restarting go-librespot"
        systemctl restart go-librespot.service || true
        local attempt
        for attempt in 1 2 3 4 5; do
            if go_librespot_healthy; then
                systemctl stop raspotify.service >/dev/null 2>&1 || true
                log "go-librespot is healthy"
                return 0
            fi
            sleep 2
        done
        log "go-librespot failed its local health check"
    fi

    # Legacy fallback is based on receiver health, not mere unit-file presence.
    if systemctl list-unit-files raspotify.service --no-legend 2>/dev/null \
            | grep -q '^raspotify.service'; then
        log "starting legacy raspotify fallback"
        systemctl stop go-librespot.service >/dev/null 2>&1 || true
        systemctl restart raspotify.service || true
    else
        log "no healthy Spotify receiver and no raspotify fallback is installed"
        return 1
    fi
}

if has_network; then
    network_state="up"
else
    network_state="down"
    mark_display_idle
fi
candidate_state="$network_state"
candidate_count=0
stuck_count=0
down_count=0
STUCK_SAMPLES="${STUCK_SAMPLES:-4}"
# Exponential backoff between consecutive stuck-receiver restarts so a
# receiver that refuses to re-join is not kicked every check interval.
RESTART_BACKOFF_BASE="${RESTART_BACKOFF_BASE:-15}"
RESTART_BACKOFF_CAP="${RESTART_BACKOFF_CAP:-300}"
restart_backoff="$RESTART_BACKOFF_BASE"
next_restart_at=0
log "initial network state=$network_state; no boot-time restart performed"

while true; do
    if has_network; then
        observed="up"
    else
        observed="down"
    fi

    if [ "$observed" = "$candidate_state" ]; then
        candidate_count=$((candidate_count + 1))
    else
        candidate_state="$observed"
        candidate_count=1
    fi

    if [ "$observed" = "down" ]; then
        reconnect_wifi
    fi

    if [ "$observed" != "$network_state" ] \
            && [ "$candidate_count" -ge "$TRANSITION_SAMPLES" ]; then
        network_state="$observed"
        if [ "$network_state" = "down" ]; then
            log "network-down transition confirmed; marking display idle"
            mark_display_idle
        else
            clear_user_wifi_prompts
            recover_receiver || true
            stuck_count=0
        fi
    fi

    # Even without a detected transition, a receiver that lost its Spotify
    # session and gave up must be kicked once the network is demonstrably up.
    if [ "$observed" = "up" ] && [ "$network_state" = "up" ] \
            && systemctl is-active --quiet go-librespot.service; then
        if receiver_has_session; then
            stuck_count=0
            if [ "$restart_backoff" -ne "$RESTART_BACKOFF_BASE" ]; then
                log "receiver session recovered; restart backoff reset to ${RESTART_BACKOFF_BASE}s"
                restart_backoff="$RESTART_BACKOFF_BASE"
                next_restart_at=0
            fi
        else
            stuck_count=$((stuck_count + 1))
            if [ "$stuck_count" -ge "$STUCK_SAMPLES" ]; then
                if [ "$SECONDS" -lt "$next_restart_at" ]; then
                    log "receiver still without Spotify session; restart deferred $((next_restart_at - SECONDS))s by backoff"
                else
                    log "receiver has no Spotify session despite network up; restarting go-librespot"
                    systemctl restart go-librespot.service || true
                    next_restart_at=$((SECONDS + restart_backoff))
                    log "next stuck-receiver restart deferred for ${restart_backoff}s"
                    if [ "$restart_backoff" -lt "$RESTART_BACKOFF_CAP" ]; then
                        restart_backoff=$((restart_backoff * 2))
                        if [ "$restart_backoff" -gt "$RESTART_BACKOFF_CAP" ]; then
                            restart_backoff="$RESTART_BACKOFF_CAP"
                        fi
                    fi
                fi
                stuck_count=0
            fi
        fi
    else
        stuck_count=0
    fi

    if [ "$observed" = "up" ] && [ "$network_state" = "up" ] && receiver_is_down; then
        down_count=$((down_count + 1))
        if [ "$down_count" -ge "$STUCK_SAMPLES" ] && [ "$SECONDS" -ge "$next_restart_at" ]; then
            log "receiver is stopped but should be running; starting go-librespot"
            systemctl reset-failed go-librespot.service >/dev/null 2>&1 || true
            if systemctl start go-librespot.service; then
                rm -f "$SWAP_MARKER"
            fi
            next_restart_at=$((SECONDS + RESTART_BACKOFF_CAP))
            down_count=0
        fi
    else
        down_count=0
    fi

    sleep "$CHECK_INTERVAL"
done
