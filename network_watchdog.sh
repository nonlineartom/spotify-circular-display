#!/usr/bin/env bash
# Debounced network-transition recovery for the Spotify receiver.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CHECK_INTERVAL="${CHECK_INTERVAL:-20}"
TRANSITION_SAMPLES="${TRANSITION_SAMPLES:-2}"
ROUTE_TARGET="${ROUTE_TARGET:-1.1.1.1}"
KIOSK_USER="${KIOSK_USER:-${SUDO_USER:-admin}}"
DISPLAY_PORT="${DISPLAY_PORT:-5000}"
export SPOTIFY_STATE_FILE="${SPOTIFY_STATE_FILE:-/run/spotify-display/spotify-state.json}"

RECEIVER_STATE_DIR="${RECEIVER_STATE_DIR:-$SCRIPT_DIR/go-librespot}"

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

receiver_is_paired() {
    # Until someone picks the display in Spotify once, there is no login to open
    # a session with, and restarting only hides the receiver from the picker.
    [ "$session_seen" -eq 1 ] || grep -qsE '"data"[[:space:]]*:[[:space:]]*"[^"]' \
        "$RECEIVER_STATE_DIR/state.json" "$RECEIVER_STATE_DIR/credentials.json"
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
    # The kernel keeps 15 characters of a process name, which is what -x compares.
    pkill -u "$uid" -x nm-connection-e 2>/dev/null || true
    pkill -u "$uid" -x nm-applet 2>/dev/null || true
}

wifi_link_up() {
    # Compare the numeric state (100 = activated); the text is localised.
    local state
    state="$(nmcli -g GENERAL.STATE device show "$1" 2>/dev/null)"
    [ "${state%% *}" = "100" ]
}

gateway_answers() {
    local gateway
    gateway="$(ip -4 route show default dev "$1" 2>/dev/null \
        | awk '{for (i = 1; i < NF; i++) if ($i == "via") {print $(i + 1); exit}}')"
    [ -n "$gateway" ] || return 1
    ping -c 1 -W 2 -I "$1" "$gateway" >/dev/null 2>&1 && return 0
    # Some routers drop ICMP but still answer ARP.
    ip neigh show to "$gateway" dev "$1" 2>/dev/null | grep -q REACHABLE
}

wifi_driver_module() {
    local path
    path="$(readlink -f "$SYS_NET_DIR/$1/device/driver/module" 2>/dev/null)" || return 1
    [ -d "$path" ] && basename "$path"
}

saved_network_in_range() {
    local visible uuid ssid
    visible="$(nmcli -g SSID device wifi list ifname "$1" --rescan no 2>/dev/null)"
    [ -n "$visible" ] || return 1
    while read -r uuid; do
        ssid="$(nmcli -g 802-11-wireless.ssid connection show "$uuid" 2>/dev/null)"
        [ -n "$ssid" ] && grep -qxF -- "$ssid" <<<"$visible" && return 0
    done < <(nmcli -g UUID,TYPE connection show 2>/dev/null \
        | awk -F: '$2 == "802-11-wireless" {print $1}')
    return 1
}

unstick_wifi() {
    # The Broadcom driver can refuse every association until its firmware is
    # reloaded (seen 2026-12-24, 02:08-09:56: 2,634 refusals after one failed
    # roam, with the network in range throughout). Returns 0 if it acted.
    local uptime
    wifi_stuck_count=$((wifi_stuck_count + 1))
    uptime="$(cut -d. -f1 "$UPTIME_FILE" 2>/dev/null)"
    if [ "$wifi_stuck_count" -ge "$WIFI_REBOOT_SAMPLES" ] \
            && [ "${uptime:-0}" -ge "$WIFI_REBOOT_MIN_UPTIME" ]; then
        log "Wi-Fi is still stuck after $wifi_stuck_count checks; rebooting"
        wifi_stuck_count=0
        systemctl reboot || true
        return 0
    fi
    [ $((wifi_stuck_count % WIFI_RESET_SAMPLES)) -eq 0 ] && [ -n "$wifi_module" ] || return 1
    log "Wi-Fi cannot join a network that is in range; reloading the $wifi_module driver"
    # This service may not load modules itself, so systemd runs the reload.
    # shellcheck disable=SC2016
    systemd-run --quiet --wait --collect --property=RuntimeMaxSec=60 /bin/sh -c \
        'PATH=/usr/sbin:/sbin:$PATH; modprobe -r --remove-holders "$1"; sleep 2; modprobe "$1"' \
        wifi-reset "$wifi_module" || log "warning: the Wi-Fi driver reload failed"
    return 0
}

reconnect_wifi() {
    command -v nmcli >/dev/null 2>&1 || return 0
    local device
    device="$(wifi_device || true)"
    if [ -z "$device" ]; then
        # An adapter this script has already seen should not have vanished.
        [ -z "$wifi_module" ] || unstick_wifi || true
        return 0
    fi
    wifi_module="$(wifi_driver_module "$device" || printf '%s' "$wifi_module")"
    if ! wifi_link_up "$device"; then
        # Out of range (a router reboot) is not a fault, so it does not count.
        if saved_network_in_range "$device" && unstick_wifi; then
            return 0
        fi
    else
        wifi_stuck_count=0
        # Re-activating an associated link cuts LAN traffic and any song still
        # streaming, so a DNS or uplink outage alone must leave it be.
        if gateway_answers "$device"; then
            wifi_silent_count=0
            return 0
        fi
        wifi_silent_count=$((wifi_silent_count + 1))
        [ "$wifi_silent_count" -ge "$WIFI_SILENT_SAMPLES" ] \
            && [ "$SECONDS" -ge "$next_wifi_retry_at" ] || return 0
        log "Wi-Fi is associated but its gateway is silent; reconnecting (next try in ${wifi_backoff}s)"
        next_wifi_retry_at=$((SECONDS + wifi_backoff))
        wifi_backoff=$((wifi_backoff * 2))
        [ "$wifi_backoff" -le "$WIFI_BACKOFF_CAP" ] || wifi_backoff="$WIFI_BACKOFF_CAP"
    fi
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

check_web_server() {
    # systemd only sees a crash. Any HTTP reply counts as alive, and a PID change
    # restarts the count, so a server that is still starting is left alone.
    local pid=""
    if systemctl is-active --quiet spotify-display.service; then
        pid="$(systemctl show spotify-display.service -p MainPID --value 2>/dev/null)"
    fi
    if [ -z "$pid" ] || [ "$pid" != "$web_pid" ] \
            || curl --silent --output /dev/null --max-time 10 \
                "http://127.0.0.1:${DISPLAY_PORT}/api/info"; then
        web_pid="$pid"
        web_hang_count=0
        return 0
    fi
    web_hang_count=$((web_hang_count + 1))
    [ "$web_hang_count" -ge "$WEB_HANG_SAMPLES" ] \
        && [ "$SECONDS" -ge "$next_web_restart_at" ] || return 0
    log "web server has not answered $web_hang_count checks; restarting spotify-display"
    next_web_restart_at=$((SECONDS + WEB_RESTART_INTERVAL))
    web_hang_count=0
    systemctl restart spotify-display.service || true
}

recover_receiver() {
    if systemctl list-unit-files go-librespot.service --no-legend 2>/dev/null \
            | grep -q '^go-librespot.service'; then
        log "network recovered; restarting go-librespot"
        systemctl restart go-librespot.service || true
        local _attempt
        for _attempt in 1 2 3 4 5; do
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
session_seen=0
down_count=0
STUCK_SAMPLES="${STUCK_SAMPLES:-4}"
# Exponential backoff between consecutive stuck-receiver restarts so a
# receiver that refuses to re-join is not kicked every check interval.
RESTART_BACKOFF_BASE="${RESTART_BACKOFF_BASE:-15}"
RESTART_BACKOFF_CAP="${RESTART_BACKOFF_CAP:-300}"
restart_backoff="$RESTART_BACKOFF_BASE"
next_restart_at=0
# After an outage, wait this many checks for the receiver to rejoin by itself.
RECOVERY_GRACE_SAMPLES="${RECOVERY_GRACE_SAMPLES:-2}"
outage_recovery=0
# Backoff for reconnecting Wi-Fi that is associated but has lost its gateway. A
# link that is actually down is retried on every check.
WIFI_SILENT_SAMPLES="${WIFI_SILENT_SAMPLES:-3}"
WIFI_BACKOFF_BASE="${WIFI_BACKOFF_BASE:-300}"
WIFI_BACKOFF_CAP="${WIFI_BACKOFF_CAP:-1800}"
wifi_silent_count=0
wifi_backoff="$WIFI_BACKOFF_BASE"
next_wifi_retry_at=0
# A failed check takes about 40 seconds, so the driver is reloaded after roughly
# three minutes and the Pi rebooted after roughly fifteen. The uptime floor stops
# a wrong password from causing back-to-back reboots.
WIFI_RESET_SAMPLES="${WIFI_RESET_SAMPLES:-5}"
WIFI_REBOOT_SAMPLES="${WIFI_REBOOT_SAMPLES:-23}"
WIFI_REBOOT_MIN_UPTIME="${WIFI_REBOOT_MIN_UPTIME:-3600}"
SYS_NET_DIR="${SYS_NET_DIR:-/sys/class/net}"
UPTIME_FILE="${UPTIME_FILE:-/proc/uptime}"
wifi_stuck_count=0
wifi_module=""
# Roughly five minutes of silence: a swapping 1 GB Pi can be slow for a while.
WEB_HANG_SAMPLES="${WEB_HANG_SAMPLES:-10}"
WEB_RESTART_INTERVAL="${WEB_RESTART_INTERVAL:-1800}"
web_pid=""
web_hang_count=0
next_web_restart_at=0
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
    else
        wifi_silent_count=0
        wifi_backoff="$WIFI_BACKOFF_BASE"
        next_wifi_retry_at=0
        wifi_stuck_count=0
    fi

    if [ "$observed" != "$network_state" ] \
            && [ "$candidate_count" -ge "$TRANSITION_SAMPLES" ]; then
        network_state="$observed"
        if [ "$network_state" = "down" ]; then
            log "network-down transition confirmed; marking display idle"
            mark_display_idle
        else
            clear_user_wifi_prompts
            stuck_count=0
            if ! systemctl is-active --quiet go-librespot.service; then
                recover_receiver || true
            elif receiver_has_session; then
                log "network recovered; receiver kept its Spotify session"
            else
                log "network recovered; waiting for the receiver to rejoin Spotify"
                # The check below already counts this pass once.
                stuck_count=$((STUCK_SAMPLES - RECOVERY_GRACE_SAMPLES - 1))
                next_restart_at=0
                outage_recovery=1
            fi
        fi
    fi

    # Even without a detected transition, a receiver that lost its Spotify
    # session and gave up must be kicked once the network is demonstrably up.
    if [ "$observed" = "up" ] && [ "$network_state" = "up" ] \
            && systemctl is-active --quiet go-librespot.service; then
        if receiver_has_session; then
            stuck_count=0
            session_seen=1
            outage_recovery=0
            if [ "$restart_backoff" -ne "$RESTART_BACKOFF_BASE" ]; then
                log "receiver session recovered; restart backoff reset to ${RESTART_BACKOFF_BASE}s"
                restart_backoff="$RESTART_BACKOFF_BASE"
                next_restart_at=0
            fi
        elif [ "$outage_recovery" -eq 1 ] || receiver_is_paired; then
            stuck_count=$((stuck_count + 1))
            if [ "$stuck_count" -ge "$STUCK_SAMPLES" ]; then
                if [ "$SECONDS" -lt "$next_restart_at" ]; then
                    log "receiver still without Spotify session; restart deferred $((next_restart_at - SECONDS))s by backoff"
                else
                    log "receiver has no Spotify session despite network up; restarting go-librespot"
                    if [ "$outage_recovery" -eq 1 ]; then
                        outage_recovery=0
                        recover_receiver || true
                    else
                        systemctl restart go-librespot.service || true
                    fi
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

    check_web_server

    sleep "$CHECK_INTERVAL"
done
