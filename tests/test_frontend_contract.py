"""Lightweight regressions for the single-file kiosk client.

These assertions intentionally cover safety contracts that are easy to lose in
an otherwise visual template. Browser-level visual tests remain a separate Pi
deployment check.
"""

from html.parser import HTMLParser
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
JOIN = (ROOT / "templates" / "join.html").read_text(encoding="utf-8")
CONNECT = (ROOT / "templates" / "connect.html").read_text(encoding="utf-8")


class _ControlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags_by_id: dict[str, tuple[str, dict[str, str | None]]] = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        element_id = attributes.get("id")
        if element_id:
            self.tags_by_id[element_id] = (tag, attributes)


def _controls():
    parser = _ControlParser()
    parser.feed(INDEX)
    return parser.tags_by_id


def _js_function(name: str) -> str:
    """Extract one simple top-level function for a small Node behavior test."""
    start = INDEX.index(f"function {name}(")
    brace = INDEX.index("{", start)
    depth = 0
    for position in range(brace, len(INDEX)):
        if INDEX[position] == "{":
            depth += 1
        elif INDEX[position] == "}":
            depth -= 1
            if depth == 0:
                return INDEX[start : position + 1]
    raise AssertionError(f"unterminated JavaScript function: {name}")


def _run_node(source: str) -> None:
    subprocess.run(["node", "-e", source], check=True, capture_output=True, text=True)


def test_volume_sender_serializes_and_delivers_latest_value_after_slow_response():
    _run_node("""
      const assert = require('node:assert/strict');
      const state = {volume: 50};
      let volSendTimer = null, volSendInFlight = false, volPendingPct = null;
      let volLastSetAt = -Infinity, timerId = 0, polls = 0;
      const timers = new Map(), requests = [], messages = [];
      const setTimeout = callback => { const id = ++timerId; timers.set(id, callback); return id; };
      const clearTimeout = id => timers.delete(id);
      const renderVolume = () => {};
      const showPlayerNotice = message => messages.push(message);
      const poll = () => polls++;
      const fetch = (url, options) => new Promise(resolve => requests.push({url, options, resolve}));
      const fire = id => { const callback = timers.get(id); timers.delete(id); return callback(); };
    """ + _js_function("setVolume") + "\nasync " + _js_function("flushVolumeSend") + """
      (async () => {
        setVolume(20);
        const first = fire(volSendTimer);
        setVolume(40);
        setVolume(80);
        assert.equal(requests.length, 1, 'a slow receiver must not allow overlapping writes');
        assert.equal(volPendingPct, 80, 'only the latest gesture value needs to be retained');
        requests[0].resolve({ok: true});
        await first;
        const last = fire(volSendTimer);
        assert.equal(requests.length, 2);
        assert.equal(JSON.parse(requests[1].options.body).percent, 80);
        requests[1].resolve({ok: false});
        await last;
        assert.equal(volSendInFlight, false);
        assert.equal(volPendingPct, null);
        assert.equal(messages.length, 1, 'failed changes need visible feedback');
        assert.equal(polls, 1, 'failed changes must reconcile receiver state');
        assert.equal(timers.size, 0);
        setVolume(35);
        const pending = fire(volSendTimer);
        requests[2].resolve({ok:true,status:202});
        await pending;
        assert.match(messages[1],/not confirmed/);
        assert.equal(polls, 2);
        assert.equal(timers.size, 0);
      })().catch(error => { console.error(error); process.exit(1); });
    """)


def test_primary_controls_are_semantic_buttons():
    controls = _controls()
    for element_id in ("skip-prev", "skip-next", "pause-btn", "light-dismiss", "tl-close", "tl-back"):
        tag, attributes = controls[element_id]
        assert tag == "button"
        assert attributes.get("type") == "button"
        assert attributes.get("aria-label")

    # Button conversion must not introduce Chromium's native padding/surface.
    control_reset = INDEX.split(".skip-btn,", 1)[1].split("}", 1)[0]
    assert "appearance: none" in control_reset
    assert "padding: 0" in control_reset
    assert "background: transparent" in control_reset


def test_playback_transport_is_single_flight_with_sse_fallback():
    assert 'new EventSource("/api/events")' in INDEX
    assert "if (pollInFlight)" in INDEX
    assert "pollQueued = true" in INDEX
    assert "setInterval(poll" not in INDEX
    assert 'result.kind === "idle"' in INDEX
    assert 'result.kind === "error"' in INDEX


def test_cancelled_primary_pointer_does_not_finalize_gesture():
    cancel_block = INDEX.split(
        'viewport.addEventListener("pointercancel"', 1
    )[1].split("});", 1)[0]
    assert "finalizeMtGesture" not in cancel_block
    assert "abortMtGesture" in cancel_block
    assert "finishBrightnessGesture(true)" in cancel_block
    assert "setBrightness(gesture.base" in INDEX


def test_single_finger_swipe_survives_capture_transfer_and_keeps_physical_direction():
    source = "\n".join((
        _js_function("swipeActionForDelta"),
        "if (swipeActionForDelta(-200) !== 'next') throw new Error('left swipe no longer skips next');",
        "if (swipeActionForDelta(200) !== 'previous') throw new Error('right swipe no longer goes previous');",
    ))
    _run_node(source)
    pointer_move = INDEX.split(
        'viewport.addEventListener("pointermove"', 1
    )[1].split("function releasePointer", 1)[0]
    assert "viewport.setPointerCapture(e.pointerId)" in pointer_move

    capture_loss = INDEX.split(
        'viewport.addEventListener("lostpointercapture"', 1
    )[1].split("});", 1)[0]
    assert "if (e.target !== viewport) return" in capture_loss
    assert "swipeGesture.captured = false" in capture_loss
    assert "activePointers.delete" not in capture_loss
    assert "cancelSwipe" not in capture_loss
    assert "abortMtGesture" not in capture_loss
    assert "finishBrightnessGesture" not in capture_loss

    pointer_up = INDEX.split(
        'viewport.addEventListener("pointerup"', 1
    )[1].split('viewport.addEventListener("pointercancel"', 1)[0]
    assert "swipeActionForDelta(dx)" in pointer_up
    assert pointer_up.index("swipeGesture = null") < pointer_up.index(
        "viewport.releasePointerCapture(e.pointerId)"
    )


def test_three_finger_backlight_gesture_has_a_mirrored_radial_hud():
    controls = _controls()
    for element_id in (
        "brightness-hud",
        "bright-backing",
        "bright-track",
        "bright-fill",
        "bright-knob",
        "bright-label",
    ):
        assert element_id in controls

    _, hud = controls["brightness-hud"]
    assert hud.get("role") == "status"
    assert hud.get("aria-label") == "Display brightness"
    assert "#bright-label { left: 152px; }" in INDEX
    assert "const BRIGHT_A0 = 180 - VOL_A1, BRIGHT_A1 = 180 - VOL_A0" in INDEX
    assert "BRIGHT_A0 + (pct / 100) * (BRIGHT_A1 - BRIGHT_A0)" in INDEX
    assert "brightArcPath(BRIGHT_A0, a)" in INDEX


def test_three_finger_promotion_is_exclusive_and_drains_contacts():
    start = INDEX.split("function startBrightnessGesture()", 1)[1].split(
        "function processBrightnessGesture", 1
    )[0]
    assert "ids.length !== 3" in start
    assert "abortMtGesture()" in start
    assert "cancelSwipe()" in start

    abort = INDEX.split("function abortMtGesture()", 1)[1].split(
        "function startBrightnessGesture", 1
    )[0]
    assert 'mtGesture.mode === "vdrag"' in abort
    assert "setVolume(mtGesture.volBase)" in abort

    pointer_down = INDEX.split(
        'viewport.addEventListener("pointerdown"', 1
    )[1].split('viewport.addEventListener("pointermove"', 1)[0]
    assert "activePointers.size === 3" in pointer_down
    assert pointer_down.index("activePointers.size === 3") < pointer_down.index("state.browsing")

    assert "gesture.moved.size === 3" in INDEX
    assert "Math.abs(dCy) >= BRIGHTNESS_START_PX" in INDEX
    assert "multiTouchDrain = activePointers.size > 0" in INDEX
    assert "three-finger vertical drag → display backlight" in INDEX


def test_backlight_requests_are_safe_semantic_and_idle_restores_active_value():
    assert 'fetch("/api/backlight", { cache: "no-store" })' in INDEX
    assert 'scheduleBrightnessMode(screenDimmed ? "idle" : "active", true)' in INDEX
    assert 'data.mode === "idle"' in INDEX
    assert "state.activeBrightness" in INDEX
    assert "brightSendInFlight" in INDEX
    assert "brightPendingIntent" in INDEX
    assert "body: JSON.stringify(intent.command)" in INDEX
    # The browser sends only logical percent/mode commands; the raw HID report
    # remains an implementation detail of the local Python controller.
    assert "report_id" not in INDEX.lower()
    assert "hidraw" not in INDEX.lower()


def test_backlight_retry_is_bounded_and_never_resurrects_stale_intent():
    assert "const BRIGHTNESS_RETRY_DELAYS_MS = [250, 750, 1500]" in INDEX
    assert "intent.retryCount < BRIGHTNESS_RETRY_DELAYS_MS.length" in INDEX
    assert "intent.revision === brightnessIntentRevision" in INDEX
    assert "brightPendingIntent === null" in INDEX
    assert 'brightTimerKind !== "retry"' in INDEX
    assert "response.status === 429 || response.status >= 500" in INDEX


def test_wake_landing_is_drained_until_every_contact_is_released():
    assert "#dimmer.wake-drain" in INDEX
    assert "const wakeContactPointers = new Set()" in INDEX
    assert 'dimmer.classList.add("wake-drain")' in INDEX
    assert "wakeContactPointers.delete(e.pointerId)" in INDEX
    assert 'dimmer.classList.remove("wake-drain")' in INDEX
    assert 'dimmer.addEventListener("pointercancel", finishWakeContact)' in INDEX
    assert 'dimmer.addEventListener("lostpointercapture", finishWakeContact)' in INDEX
    wake = INDEX.split("function wakeScreen", 1)[1].split(
        "function finishWakeContact", 1
    )[0]
    assert wake.index('dimmer.classList.add("wake-drain")') < wake.index(
        "setScreenDimmed(false)"
    )
    finish = INDEX.split("function finishWakeContact", 1)[1].split(
        "function clearWakeContactDrain", 1
    )[0]
    assert "if (wakeContactPointers.size) return" in finish
    dim = INDEX.split("function setScreenDimmed", 1)[1].split(
        "function observeFrame", 1
    )[0]
    assert "if (screenDimmed === dimmed) return" in dim


def test_lrc_fraction_is_normalized_to_milliseconds():
    assert '.padEnd(3, "0").slice(0, 3)' in INDEX
    assert "parseInt(m[3]) * 10" not in INDEX


def test_lyric_cues_follow_seeks_without_rewriting_the_same_line():
    _run_node("""
      const assert = require('node:assert/strict');
      const performance = {now: () => 0};
      const state = {progressMs:0, lastUpdate:0, durationMs:7000, isPlaying:true};
      let lyricsLines = [], currentLyricIdx = -1, visible, writes = 0;
      const lyricsWrap = {classList:{toggle(name, value){visible=value;}}};
      function cue() {
        return {style:{}, set textContent(text){this.text = text; writes++;}};
      }
      const lyricCurrent = cue(), lyricNext = cue();
      function check(current, next) {
        assert.deepEqual([lyricCurrent.text, lyricNext.text], [current, next]);
      }
    """ + _js_function("setLyrics") + "\n" + _js_function("updateLyrics") + """
      setLyrics([{time:500, text:"Intro"}, {time:2000, text:"First"},
        {time:2000, text:"Second"}, {time:5500, text:"Outro"}]);
      assert(visible);
      check("", "Intro");
      updateLyrics(500);
      check("Intro", "First");
      const before = writes;
      updateLyrics(1999);
      assert.equal(writes, before);
      updateLyrics(2000);
      check("Second", "Outro");
      updateLyrics(6000);
      check("Outro", "");
      state.progressMs = 1000;
      state.stale = true;
      updateLyrics(6000);
      check("Intro", "First");
      state.progressMs = 0;
      updateLyrics(6000);
      check("", "Intro");
      setLyrics([]);
      assert(!visible);
      check("", "");
    """)


def test_tracks_has_an_accessible_dialog_and_own_working_navigation():
    controls = _controls()
    _, tracks = controls["tracklist"]
    assert tracks.get("role") == "dialog"
    assert tracks.get("aria-hidden") == "true"
    assert tracks.get("aria-modal") == "true"
    assert tracks.get("aria-labelledby") == "tl-heading"
    assert 'tlCloseBtn.addEventListener("click", closeTracklist)' in INDEX
    assert "{% set dock = 'tracks' %}{% include 'music-dock.html' %}" in INDEX
    assert '#viewport.tracklisting #display-nav { visibility: hidden; }' in INDEX
    assert 'id="time-row" aria-hidden="true"' in INDEX
    assert 'id="pill" role="status"' not in INDEX


def test_join_page_describes_receiver_bound_private_pairing():
    assert "link a household spotify account" in JOIN.lower()
    assert "one-use link expires quickly" in JOIN.lower()
    assert "bound to the account currently playing" in JOIN.lower()
    assert "household link itself stays saved" in JOIN.lower()
    assert "spotify asks that member to reauthorize" in JOIN.lower()
    assert "never another person’s library" in JOIN.lower()
    assert 'href="/login"' in JOIN
    assert "/login?playlist=" not in JOIN
    assert "your library is linked" in CONNECT.lower()
    assert "house picks" in CONNECT.lower()


def test_wled_refresh_is_slow_and_sleeps_with_the_screen():
    assert 'fetch("/api/wled/discovered?routine=1")' in INDEX
    assert "const WLED_DEVICES_INTERVAL = 30000" in INDEX
    assert "setInterval(refreshWled" not in INDEX
    assert "if (wledRefreshTimer) clearTimeout(wledRefreshTimer)" in INDEX


def test_empty_crate_payload_is_authoritative_and_clears_private_ui():
    apply_payload = INDEX.split("function applyCratePayload", 1)[1].split(
        "function refreshCrateData", 1
    )[0]
    clear = INDEX.split("function clearCrateUi", 1)[1].split(
        "function renderCrateData", 1
    )[0]
    assert "Array.isArray(data.sections)" in apply_payload
    assert "crateData = data" in apply_payload
    assert "data.sections.length" not in apply_payload
    for stale_surface in (
        "crateItems = []",
        "crateCards = []",
        "crateChips.replaceChildren()",
        "crateBelt.replaceChildren()",
        'capTitle.textContent = showEmptyMessage ? "No records available"',
    ):
        assert stale_surface in clear


def test_building_crate_is_transient_preserves_stale_data_and_retries_quickly():
    source = "\n".join((
        "let crateData = { sections: [{ title: 'Private old shelf' }] };",
        "const previous = crateData;",
        "let crateBuilding = false, shelfRetryAt = 0, shelfFetchedAt = 0, shelfRetryTimer = null;",
        "const CRATE_BUILD_RETRY_MS = 3000, CRATE_CACHE_MS = 120000;",
        'let crateProfileState = "linked";',
        "const scheduled = []; let loading = 0, preloaded = 0, rendered = 0;",
        "function applyCrateProfileSignal() {}",
        "function crateProfileNeedsLink() { return false; }",
        "function refreshCratePairingLink() {}",
        "function scheduleCrateRetry(delay) { scheduled.push(delay); }",
        "function renderCrateLoading() { loading++; }",
        "function preloadCrateImages() { preloaded++; }",
        "function renderCrateData() { rendered++; }",
        _js_function("applyCratePayload"),
        'if (applyCratePayload({ sections: [], building: true, profile_state: "linked", profile_epoch: "epoch-a" }, 100)) throw new Error("building accepted as ready");',
        "if (crateData !== previous || !crateBuilding) throw new Error('completed shelf was not preserved');",
        "if (loading !== 0 || scheduled[0] !== 3000 || shelfRetryAt !== 3100) throw new Error('warm building state handled incorrectly');",
        "crateData = null;",
        'applyCratePayload({ sections: [], building: true, profile_state: "linked", profile_epoch: "epoch-a" }, 200);',
        "if (loading !== 1) throw new Error('cold building state did not show loading');",
        'const ready = { sections: [], building: false, profile_state: "linked", profile_epoch: "epoch-a" };',
        "if (!applyCratePayload(ready, 300)) throw new Error('ready empty payload rejected');",
        "if (crateData !== ready || crateBuilding || shelfFetchedAt !== 300) throw new Error('ready payload not committed');",
        "if (preloaded !== 1 || rendered !== 1) throw new Error('ready payload not rendered');",
    ))
    _run_node(source)
    assert "const CRATE_BUILD_RETRY_MS = 3000" in INDEX
    assert "scheduleCrateRetry(CRATE_BUILD_RETRY_MS)" in INDEX


def test_profile_epoch_handoff_synchronously_invalidates_private_crate():
    source = "\n".join((
        "const CRATE_PROFILE_STATES = new Set(['linked', 'unlinked', 'reauth_required', 'no_receiver']);",
        "let crateProfileSeen = true, crateProfileState = 'linked', crateProfileEpoch = 'epoch-a';",
        "let crateProfileRevision = 4, crateJoinUrl = 'https://display.test/join?pair=old';",
        "let cratePairingUnavailable = false, clears = 0, renders = 0;",
        "let crateData = { sections: [{ title: 'Private shelf' }] };",
        "function refreshCratePairingLink() { return Promise.resolve(false); }",
        "function invalidateCrateContents() { clears++; crateData = null; }",
        "function renderCrateProfilePrompt() { renders++; }",
        _js_function("crateProfileSignal"),
        _js_function("currentCrateProfileMatches"),
        _js_function("crateProfileNeedsLink"),
        _js_function("applyCrateProfileSignal"),
        "if (applyCrateProfileSignal({profile_state: 'linked', profile_epoch: 'epoch-a'})) throw new Error('same profile changed');",
        "if (clears !== 0 || crateData === null) throw new Error('same profile was cleared');",
        "if (!applyCrateProfileSignal({profile_state: 'unlinked', profile_epoch: 'epoch-b'})) throw new Error('handoff missed');",
        "if (clears !== 1 || crateData !== null) throw new Error('private crate was not synchronously cleared');",
        "if (crateProfileEpoch !== 'epoch-b' || crateProfileState !== 'unlinked' || crateProfileRevision !== 5) throw new Error('new context not committed');",
        "if (crateJoinUrl !== null) throw new Error('old pairing URL crossed handoff');",
        "if (!applyCrateProfileSignal({profile_state: 'reauth_required', profile_epoch: 'epoch-c'})) throw new Error('reauthorization transition missed');",
        "if (clears !== 2 || crateProfileState !== 'reauth_required' || crateProfileEpoch !== 'epoch-c') throw new Error('reauthorization context not committed');",
    ))
    _run_node(source)
    apply_payload = INDEX.split("function applyCratePayload", 1)[1].split(
        "function refreshCrateData", 1
    )[0]
    assert "applyCrateProfileSignal(data, { required: true })" in apply_payload
    assert "profile_name" not in INDEX
    assert "username" not in INDEX.lower()
    assert "account_id" not in INDEX.lower()


def test_profile_context_arrives_on_playback_sse_and_idle_headers():
    assert 'response.headers.get("X-Spotify-Profile-State")' in INDEX
    assert 'response.headers.get("X-Spotify-Profile-Epoch")' in INDEX
    assert "observeReceiverProfile(result.data)" in INDEX
    assert "observeReceiverProfile(result.data || result.profile)" in INDEX
    assert "const data = JSON.parse(event.data)" in INDEX
    assert "observeReceiverProfile(data)" in INDEX
    poll_apply = INDEX.split('lastPlaybackSuccessAt = diagnostics.lastSuccessAt;', 1)[1].split(
        "renderDiagnostics();", 1
    )[0]
    assert poll_apply.index("observeReceiverProfile") < poll_apply.index("applyPlaybackData")


def test_explorer_profile_adapter_never_rolls_back_a_receiver_handoff():
    _run_node("\n".join((
        "const CRATE_PROFILE_STATES = new Set(['linked', 'unlinked', 'reauth_required', 'no_receiver']);",
        "let crateProfileSeen = true, crateProfileState = 'linked', crateProfileEpoch = 'epoch-b', crateProfileRevision = 2;",
        "let applied = 0, unknown = 0;",
        "function markCrateProfileUnknown() {unknown++;}",
        "function applyCrateProfileSignal(data) {applied++;crateProfileState=data.profile_state;crateProfileEpoch=data.profile_epoch;}",
        _js_function("crateProfileSignal"),
        _js_function("currentCrateProfileMatches"),
        _js_function("acceptExplorerProfile"),
        "if (acceptExplorerProfile({profile_state:'linked',profile_epoch:'epoch-a'},1)) throw new Error('stale explorer response rolled back the receiver');",
        "if (applied !== 0 || crateProfileEpoch !== 'epoch-b') throw new Error('stale explorer response mutated profile');",
        "if (!acceptExplorerProfile({profile_state:'linked',profile_epoch:'epoch-b'},1)) throw new Error('current context wrongly rejected');",
        "if (!acceptExplorerProfile({profile_state:'unlinked',profile_epoch:'epoch-c'},2)) throw new Error('new explorer context was ignored');",
        "if (acceptExplorerProfile({sections:[]},2)) throw new Error('missing profile context accepted');",
        "if (unknown !== 1) throw new Error('missing context did not fail closed');",
    )))


def test_crate_invalidation_retires_the_explorer_in_the_same_turn():
    _run_node("\n".join((
        "let crateData = {}, crateBuilding = true, shelfFetchedAt = 0, shelfRetryAt = 0, shelfRetryTimer = null;",
        "let explorerClears = 0, shelfClears = 0, trackClears = 0;",
        "const state = {tracklisting:true}; function closeTracklist() {trackClears++;}",
        "const explorerUi = {invalidateProfile() {explorerClears++;}};",
        "function cancelCratePreloads() {} function renderCrateProfilePrompt() {}",
        "function clearCrateUi() {shelfClears++;}",
        _js_function("invalidateCrateContents"),
        "invalidateCrateContents();",
        "if (explorerClears !== 1 || shelfClears !== 1 || trackClears !== 1 || crateData !== null) throw new Error('private surfaces did not clear together');",
    )))


def test_crate_launch_is_epoch_bound_and_recovers_from_stale_409():
    launch = INDEX.split("async function launchItem(item)", 1)[1].split(
        "// Warm only the likely-visible sleeves", 1
    )[0]
    assert "profile_epoch: launchProfileEpoch" in launch
    assert 'r.status === 409 && responseData.code === "profile_changed"' in launch
    assert "applyCrateProfileSignal(responseData, { required: true, forceClear: true })" in launch
    assert "queueCrateRefreshForProfile()" in launch
    assert "launchProfileRevision !== crateProfileRevision" in launch


def test_unlinked_crate_uses_safe_generic_copy_and_pairing_cta():
    controls = _controls()
    tag, prompt = controls["crate-profile-prompt"]
    assert tag == "div"
    assert prompt.get("role") == "status"
    link_tag, link = controls["crate-profile-link"]
    assert link_tag == "span"
    assert "hidden" in link
    assert "House picks are showing" in INDEX
    assert "Link this household Spotify account to show its playlists and albums" in INDEX
    assert "Household Spotify linking is temporarily unavailable" in INDEX
    assert "Linked libraries return automatically. Everyone else sees House picks" in INDEX
    assert 'fetch("/api/idle/playlists"' in INDEX
    assert 'url.protocol === "http:" || url.protocol === "https:"' in INDEX
    assert "crateProfileCopy.textContent = message" in INDEX
    assert 'crateProfileState === "reauth_required" ? "link again at " : "open "' in INDEX
    assert "crateProfileLink.href" not in INDEX


def test_reauthorization_state_falls_back_to_house_picks_and_links_again_privately():
    assert '"reauth_required"' in INDEX
    assert "This household Spotify account needs to be linked again" in INDEX
    assert "Spotify reauthorization is temporarily unavailable" in INDEX
    assert "Link this household Spotify account again to restore its albums and playlists" in INDEX
    assert "function crateProfileNeedsLink()" in INDEX
    assert 'crateProfileState === "unlinked" || crateProfileState === "reauth_required"' in INDEX
    assert "profile_name" not in INDEX
    assert "username" not in INDEX.lower()
    assert "account_id" not in INDEX.lower()


def test_rotation_is_explicitly_labelled_as_top_listening_approximation():
    source = "\n".join((
        "function stableSectionKey(section, index) { return String(section && section.id || section && section.title || 'section-' + index); }",
        _js_function("crateSectionIsTopListening"),
        _js_function("crateSectionDisplayTitle"),
        "const rotation = { id: 'rotation', title: 'Your rotation' };",
        "if (!crateSectionIsTopListening(rotation, 0)) throw new Error('rotation section not recognized');",
        "if (crateSectionDisplayTitle(rotation, 0) !== 'Top listening') throw new Error('rotation approximation label missing');",
        "if (crateSectionDisplayTitle({ id: 'house', title: 'House picks' }, 1) !== 'House picks') throw new Error('house label changed');",
    ))
    _run_node(source)
    assert '"Top-listening approximation"' in INDEX


def test_missing_profile_context_fails_closed_and_pairing_does_not_wait_for_crate():
    fetcher = INDEX.split("async function fetchNowPlaying", 1)[1].split(
        "function noteActivity", 1
    )[0]
    assert "missing receiver profile context" in fetcher
    assert "crateProfileSignal(data)" in fetcher
    assert "markCrateProfileUnknown()" in INDEX
    assert "else if (outage) markCrateProfileUnknown()" in INDEX
    assert "if (!trusted) markCrateProfileUnknown()" in INDEX
    apply_signal = INDEX.split("function applyCrateProfileSignal", 1)[1].split(
        "function markCrateProfileUnknown", 1
    )[0]
    assert "changed && crateProfileNeedsLink()" in apply_signal
    assert "refreshCratePairingLink()" in apply_signal


def test_idle_transition_closes_tracklist_and_neutralises_artwork():
    idle = INDEX.split("function applyIdlePlayback()", 1)[1].split(
        "function shouldUse45Rpm", 1
    )[0]
    assert "if (state.tracklisting) closeTracklist()" in idle
    assert "tlPicker.replaceChildren()" in idle
    assert "stageNeutralArtwork(null)" in idle
    assert idle.index('state.trackName = ""') < idle.index("stageNeutralArtwork(null)")
    assert 'state.artUrl = ""' in INDEX
    assert "else if (!artUrl && trackChanged)" in INDEX
    assert "stageNeutralArtwork(newKey)" in INDEX
    assert "epoch invalidates every older image/palette promise" in INDEX


def test_light_discovery_links_to_the_single_settings_editor_and_never_writes():
    assert "updateWledChipVisibility()" in _js_function("applyPlaybackData")
    tag, chip = _controls()["wled-chip"]
    assert tag == "a"
    assert chip["href"] == "/owner?section=lighting"
    assert "/api/wled/devices" not in INDEX
    assert "wled-modal" not in _controls()
    assert "setTimeout(dismissLightPrompt, 20000)" in INDEX
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const lightPrompt = {}, wledChip = {querySelector() {return {};}};",
        "let screenDimmed = false, utilityPanelOpen = false, lightPromptTimer = null;",
        "const state = {trackId:null}, connectionStatus = {textContent:''}, dismissedLights = new Set();",
        "let needsLink=false;function crateProfileNeedsLink() {return needsLink;}",
        "let suggestedLights = ['first'];",
        "const setTimeout = () => 1; const clearTimeout = () => {};",
        _js_function("updateWledChipVisibility"),
        _js_function("dismissLightPrompt"),
        "updateWledChipVisibility();assert(!lightPrompt.hidden);",
        "dismissLightPrompt();updateWledChipVisibility();assert(lightPrompt.hidden);",
        "suggestedLights.push('second');updateWledChipVisibility();assert(!lightPrompt.hidden);",
        "needsLink=true;updateWledChipVisibility();assert(lightPrompt.hidden);needsLink=false;",
        "state.trackId='playing';updateWledChipVisibility();assert(lightPrompt.hidden);",
        "state.trackId=null;screenDimmed=true;updateWledChipVisibility();assert(lightPrompt.hidden);",
    )))


def test_reduced_motion_and_static_scenes_do_not_run_full_rate():
    assert "requestAnimationFrame" not in _js_function("tlUpdateHighlight")
    assert "if (REDUCED_MOTION) {\n        crateScroll = crateTarget" in INDEX
    assert "minimizeProg = minTarget" in INDEX
    assert "function animationNeedsFullRate()" in INDEX
    assert "animationWakeTimer = setTimeout" in INDEX
    assert "cruise || (REDUCED_MOTION && state.isPlaying) ? msToNextUpdate() : 1000" in INDEX
    assert "!state.tracklisting && !state.browsing" in INDEX
    assert "scheduleAnimation(true)" in INDEX.split("function startRecordFlip", 1)[1].split(
        "function stageArtworkBundle", 1
    )[0]


def test_tracks_dialog_traps_only_at_edges_and_inerts_background():
    assert 'setModalLayersInert("utility", [...sharedPlayerBackgroundLayers, tlEl], open)' in INDEX
    assert 'setModalLayersInert("tracklist", tracklistBackgroundLayers, true)' in INDEX
    assert 'setModalLayersInert("tracklist", tracklistBackgroundLayers, false)' in INDEX
    assert "record.owners.add(owner)" in INDEX
    assert "layer.inert = record.initial" in INDEX
    assert "document.activeElement === (e.shiftKey ? first : last)" in INDEX
    assert "(e.shiftKey ? last : first).focus()" in INDEX
    _run_node("\n".join((
        "const modalInertRecords = new Map();",
        _js_function("setModalLayersInert"),
        "const shared = { inert: false }; const preInert = { inert: true };",
        'setModalLayersInert("tracklist", [shared, preInert], true);',
        'setModalLayersInert("utility", [shared], true);',
        'setModalLayersInert("tracklist", [shared, preInert], false);',
        'if (!shared.inert || !preInert.inert) throw new Error("overlap/original inert state lost");',
        'setModalLayersInert("utility", [shared], false);',
        'if (shared.inert || !preInert.inert) throw new Error("final inert state not restored");',
    )))


def test_failed_current_artwork_commits_neutral_without_losing_retry_url():
    source = "\n".join((
        'let artworkEpoch = 7;',
        'let artworkLoadFailedAt = -Infinity;',
        'const state = { playbackKey: "track-7", artUrl: "https://cdn.example/art?x=1&sig=abc" };',
        'const NEUTRAL_ART_URL = "neutral-art";',
        'const commits = [];',
        'function commitArtworkBundle(url, palette) { commits.push([url, palette]); }',
        _js_function("artworkRequestIsCurrent"),
        _js_function("failArtworkBundle"),
        'if (!failArtworkBundle(7, state.artUrl)) throw new Error("current failure ignored");',
        'if (state.artUrl !== "https://cdn.example/art?x=1&sig=abc") throw new Error("desired URL lost");',
        'if (commits.length !== 1 || commits[0][0] !== NEUTRAL_ART_URL || commits[0][1] !== null) throw new Error("neutral not committed");',
        'if (!(artworkLoadFailedAt > 0)) throw new Error("retry timestamp missing");',
        'if (failArtworkBundle(6, state.artUrl)) throw new Error("stale failure committed");',
        'if (commits.length !== 1) throw new Error("stale request changed artwork");',
    ))
    _run_node(source)
    assert "artworkLoadFailedAt > 0 && now - artworkLoadFailedAt > 15000" in INDEX
    load = INDEX.split("async function loadArtworkBundle", 1)[1].split(
        "function setTrackTitle", 1
    )[0]
    assert "failArtworkBundle(epoch, url)" in load


def test_css_url_serialization_preserves_ampersands_and_quotes_at_runtime():
    source = "\n".join((
        _js_function("cssUrl"),
        'const input = "https://cdn.example/cover?size=300&sig=one\\\"two";',
        'const output = cssUrl(input);',
        'if (output.includes("&amp;")) throw new Error("HTML entity leaked into CSS URL");',
        'if (!output.includes("&sig=")) throw new Error("query separator lost");',
        'if (JSON.parse(output.slice(4, -1)) !== input) throw new Error("CSS URL did not round-trip");',
    ))
    _run_node(source)
    assert "backgroundImage = cssUrl(el._imageUrl)" in INDEX
    assert "backgroundImage = cssUrl(img)" in INDEX


def test_routine_stream_recycle_keeps_the_shelf_and_reverifies_at_once():
    _run_node("\n".join((
        "const sources = [], polls = [];let unknown = 0;",
        "class EventSource {constructor(){sources.push(this);} addEventListener(){} close(){}}",
        "const window = {EventSource}, diagnostics = {};",
        "let eventSource = null, sseConnected = false, sseRetryTimer = null, sseRetryDelayMs = 1000;",
        "const SSE_RETRY_MIN_MS = 1000, SSE_RETRY_MAX_MS = 60000, POLL_SSE_SAFETY_MS = 15000;",
        "function setTimeout() {return 1;} function renderDiagnostics() {}",
        "function markCrateProfileUnknown() {unknown++;} function schedulePoll(delay) {polls.push(delay);}",
        _js_function("connectPlaybackEvents"),
        "connectPlaybackEvents();sources[0].onopen();sources[0].onerror();",
        "if (unknown) throw new Error('a planned recycle cleared the shelf');",
        "if (polls.pop() !== 0) throw new Error('identity was not re-verified immediately');",
    )))


def test_swipe_preview_and_commit_share_the_same_thresholds_and_ignore_speed():
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const viewport = {clientWidth:1080}, SWIPE_COOLDOWN = 900, SWIPE_VERTICAL_RATIO = 0.55;",
        "let lastSwipeAt = -Infinity;",
        _js_function("swipeThreshold"),
        _js_function("swipeStrength"),
        "assert.equal(swipeStrength(-360, 5, 3800), 1);",
        "assert.equal(swipeStrength(240, 160, 4000), 0);",
        "assert.equal(swipeStrength(107, 0, 4000) < 1, true);",
        "assert.equal(swipeStrength(2, 0, 4000), 0);",
        "lastSwipeAt=4000;assert.equal(swipeStrength(200, 0, 4700), 0);",
    )))
    assert "swipeStrength(dx, dy, performance.now())" in INDEX
    assert "if (swipeStrength(dx, dy, now) === 1)" in INDEX
    assert "SWIPE_MAX_TIME" not in INDEX
    assert "SWIPE_MIN_VELOCITY" not in INDEX


def test_shelf_launch_needs_both_ends_on_the_same_visible_face_without_dragging():
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const face = {}, other = {}, document = {elementFromPoint(x,y) {",
        "  return {closest() {return y > 710 ? null : x > 720 ? other : face;}}; }};",
        _js_function("touchedSleeve"),
        _js_function("crateTap"),
        "const tap = (x,y,p={},q={}) => !!crateTap({startX:x,startY:y,face,...p},{clientX:x,clientY:y,...q});",
        "assert(tap(690,590));assert(!tap(540,720));assert(!tap(540,590,{face:other}));",
        "assert(!tap(540,475,{}, {clientY:705}));assert(!tap(540,475,{moved:true}));",
        "assert(!tap(540,475,{face:null}));",
    )))
    assert "if (shelfLaunch || !item) return" in INDEX
    assert "if (item.playable === false)" in _js_function("launchItem")


def test_playback_confirmation_requires_receiver_evidence_and_same_listener():
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const album={uri:'spotify:album:new'}, list={uri:'spotify:playlist:p'};",
        "const old={trackId:'a', trackUri:'spotify:track:a', albumId:'old', isPlaying:true,",
        "  playbackKey:'a', position:5000,progressMs:5000,lastUpdate:100,profileRevision:3};",
        "const state={...old,lastUpdate:110};",
        _js_function("playbackMatches"),
        "assert(!playbackMatches(album,null,old,true));",
        "assert(!playbackMatches(list,null,old,true));",
        "assert(!playbackMatches(list,null,{...old,albumId:''},true),'late album metadata does not imply a playlist switch');",
        "state.albumId='new';state.playbackKey='b';state.trackUri='spotify:track:b';",
        "assert(playbackMatches(album,null,old,false));",
        "assert(!playbackMatches(album,'spotify:track:a',old,true));",
        "assert(playbackMatches(list,null,old,false));",
        "state.stale=true;assert(!playbackMatches(album,null,old,true));",
        "state.stale=false;state.isPlaying=false;assert(!playbackMatches(album,null,old,true));",
        "state.isPlaying=true;state.lastUpdate=100;assert(!playbackMatches(album,null,old,true));",
        "const PLAY_TIMEOUT_MS=10000;let crateProfileRevision=3, polls=0, time=0;",
        "const performance={now:()=>time}, setTimeout = callback=>{time+=100;callback();};",
        "function poll() {polls++;}",
        "async " + _js_function("confirmPlayback"),
        "(async()=>{",
        "  const options={item:album,prior:old,confirmed:false};",
        "  assert.equal(await confirmPlayback(options),false);assert.equal(polls,10);",
        "  state.lastUpdate=120;assert(await confirmPlayback(options));",
        "  crateProfileRevision++;assert(!await confirmPlayback(options));",
        "  assert.equal(polls,10);",
        "})().catch(error=>{console.error(error);process.exit(1);});",
    )))
    assert "fetch(" not in _js_function("confirmPlayback")
    assert "shelfLaunchedAt" not in INDEX


def test_track_change_only_moves_the_highlight_within_an_album():
    refresh = _js_function("refreshTracklist")
    assert "tlLoadedAlbum === tlViewKey()) tlUpdateHighlight()" in refresh
    assert "loadTlShelf()" in refresh
    assert "scrollTop" not in _js_function("tlUpdateHighlight")
    assert "if (!state.isPlaying && !state.isBuffering && state.trackId)" in INDEX


def test_kiosk_pages_always_offer_a_way_back_to_the_player():
    assert '<a id="back-to-player" class="back-link hidden" href="/">' in CONNECT
    assert "['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname)" in CONNECT
    owner = (ROOT / "static" / "owner.js").read_text(encoding="utf-8")
    assert "const onDisplay = !!overview.local_kiosk;" in owner
    assert '$("pairing-open").hidden = onDisplay;' in owner


_PLATTER = "\n".join((
    "const REDUCED_MOTION = false, SPIN_RAMP = 4000;let clock = 1000;const performance = {now:() => clock};",
    "let spinTarget = 1, spinSpeed = 1, spinStartSpeed = 1, spinStartTime = 0, returningToZero = false;",
    "let cruise = null, frameProbeUntil = 0;function endCruise() {}",
    "let currentAngle = 200, browseStartAngle = 0, browseTargetAngle = 0, browseTimer = null;",
    "function scheduleAnimation() {} function updateShelf() {} function armBrowseTimeout() {} function setCrateMenu() {}",
    "const list = {add(){},remove(){}}, viewport = {classList:list}, shelf = {classList:list};",
    "const state = {trackId:'t',isPlaying:true,isBuffering:false,stale:false,browsing:false};",
))


def test_leaving_the_shelf_does_not_restart_the_motor_while_music_plays():
    _run_node("\n".join((
        _PLATTER,
        *(_js_function(name) for name in ("platterRunning", "resumePlatter", "setSpinTarget",
                                          "enterBrowse", "exitBrowse")),
        "enterBrowse();exitBrowse();",
        "if (spinSpeed !== 1 || spinTarget !== 1) throw new Error('the record spun up again');",
        "enterBrowse();state.isPlaying = false;state.isBuffering = true;exitBrowse();",
        "if (spinSpeed !== 1) throw new Error('buffering is not a stop');",
        "enterBrowse();state.isBuffering = false;exitBrowse();",
        "if (spinSpeed !== 0 || spinTarget !== 0) throw new Error('paused music must stay still');",
        "state.isPlaying = true;setSpinTarget(1);",
        "if (spinSpeed !== 0 || spinTarget !== 1) throw new Error('a real start keeps the motor ramp');",
    )))


def test_a_lost_connection_or_buffering_does_not_restart_or_freeze_the_record():
    _run_node("\n".join((
        "let lastPlaybackSuccessAt = 1, platterInterrupted = false;const PLAYBACK_ERROR_GRACE_MS = 0, diagnostics = {failures:9};",
        _PLATTER,
        "let utilityPanelOpen = false, crateTarget = null, crateScroll = 0, flipStartTime = 0, mtGesture = null, minimizeProg = 0;",
        "function markCrateProfileUnknown() {} function crateProfileSignal() {} function currentProgressMs() {return 0;}",
        "function setConnectionMessage() {} function renderDiagnostics() {}",
        *(_js_function(name) for name in ("platterRunning", "resumePlatter", "setSpinTarget",
                                          "animationNeedsFullRate", "handlePlaybackError")),
        "state.isPlaying = false;state.isBuffering = true;",
        "if (!animationNeedsFullRate()) throw new Error('the record froze while buffering');",
        "handlePlaybackError({status:0});handlePlaybackError({status:0});",
        "if (spinTarget !== 0 || !platterInterrupted) throw new Error('forgot the music was playing');",
    )))
    good_reply = _js_function("applyPlaybackData")
    assert "(!playbackSeen || platterInterrupted) && platterRunning()) resumePlatter()" in good_reply
    assert "platterInterrupted = false" in _js_function("applyIdlePlayback")


def test_animation_clock_keeps_the_time_spent_drawing():
    _run_node("\n".join((
        "let clock = 1000, lastFrameTime = 1000, animationRaf = null, animationWakeTimer = null;",
        "const performance = {now:() => clock};let screenDimmed = false, frameFollowsFrame = false;",
        "function requestAnimationFrame() {return 1;} function animate() {} function animationNeedsFullRate() {return true;}",
        _js_function("scheduleAnimation"),
        "clock = 1009;scheduleAnimation();",
        "if (lastFrameTime !== 1000) throw new Error('drawing time was dropped');",
        "animationRaf = null;clock = 9000;scheduleAnimation(true);",
        "if (lastFrameTime !== 9000) throw new Error('a parked loop must not jump');",
    )))


CRUISE_HARNESS = "\n".join((
    "let clock = 1000;const performance = {now:() => clock};",
    "const document = {timeline:{currentTime:1000}};",
    "const FLAG_COMPOSITOR_SPIN = true, WOBBLE_PX = 0.7, REDUCED_MOTION = false;",
    "const state = {isPlaying:true, browsing:false, tracklisting:false, stale:false, progressMs:0, lastUpdate:1000};",
    "let currentAngle = 350, spinTarget = 1, spinSpeed = 1, rpmCurrent = 100 / 3, rpmTarget = 100 / 3;",
    "let minimizeProg = 0, flipStartTime = 0, utilityPanelOpen = false, mtGesture = null, cruise = null;",
    "let drawn = [], cancelled = 0, frames = null;",
    "const vinyl = {animate:(keyframes, timing) => {frames = {keyframes, timing};"
    "return {startTime:null, currentTime:0, cancel:() => cancelled++};}};",
    "function applyVinylTransform() {drawn.push(currentAngle);}",
    "function near(a, b) {return Math.abs(a - b) < 0.01;}",
))


def test_steady_spin_hands_over_to_the_compositor_and_back_without_a_jump():
    _run_node("\n".join((
        CRUISE_HARNESS,
        *(_js_function(name) for name in ("spinIsSteady", "startCruise", "platterAngle", "endCruise")),
        "if (!spinIsSteady()) throw new Error('full speed is steady');",
        "startCruise();",
        "if (!near(frames.timing.duration, 1800) || frames.timing.iterations !== Infinity) throw new Error('wrong speed');",
        "if (!frames.keyframes.transform[0].startsWith('rotate(350.00deg)')) throw new Error('jumped on the way in');",
        "if (!frames.keyframes.transform[1].startsWith('rotate(710.00deg)')) throw new Error('must be one whole turn');",
        "cruise.animation.currentTime = 1800 * 1000 + 450;",
        "if (!near(platterAngle(), 80)) throw new Error('lost the angle');",
        "endCruise();endCruise();",
        "if (!near(currentAngle, 80) || !near(drawn[0], 80)) throw new Error('jumped on the way out');",
        "if (cancelled !== 1 || cruise !== null) throw new Error('left the animation running');",
    )))


def test_anything_that_moves_the_record_differently_ends_the_steady_spin():
    _run_node("\n".join((
        CRUISE_HARNESS, _js_function("spinIsSteady"),
        "const changes = {stop:() => {spinTarget = 0;}, ramp:() => {spinSpeed = 0.5;}, single:() => {rpmTarget = 45;},",
        "  flip:() => {flipStartTime = 1;}, shelf:() => {state.browsing = true;}, morph:() => {minimizeProg = 0.2;},",
        "  tracks:() => {state.tracklisting = true;}, menu:() => {utilityPanelOpen = true;}, twist:() => {mtGesture = {mode:'twist'};}};",
        "for (const [name, change] of Object.entries(changes)) {",
        "  spinTarget = spinSpeed = 1;rpmTarget = rpmCurrent;flipStartTime = minimizeProg = 0;",
        "  state.browsing = state.tracklisting = utilityPanelOpen = false;mtGesture = null;",
        "  if (!spinIsSteady()) throw new Error('bad reset');",
        "  change();if (spinIsSteady()) throw new Error(name + ' kept cruising');",
        "}",
    )))
    # These set currentAngle from outside the frame loop, so they take it back first.
    assert _js_function("enterBrowse").index("endCruise()") < _js_function("enterBrowse").index("browseStartAngle =")
    gesture = _js_function("processMtGesture")
    assert gesture.index("endCruise()") < gesture.index("currentAngle = (")
    launch = _js_function("prepareExplorerPlayback")
    assert launch.index("endCruise()") < launch.index("currentAngle = 0")


def test_cruising_wakes_for_the_ring_and_the_next_lyric_only():
    _run_node("\n".join((
        CRUISE_HARNESS,
        "const PROGRESS_DRAW_INTERVAL = 250;let lastProgressDraw = 1000, currentLyricIdx = 0;",
        "let lyricsLines = [{time:0}, {time:5000}];",
        _js_function("msToNextUpdate"),
        "if (msToNextUpdate() !== 250) throw new Error('ring step');",
        "lyricsLines[1].time = 90;if (msToNextUpdate() !== 90) throw new Error('lyric should be on time');",
        # A menu covers the ring and lyrics, so both stay overdue: no busy loop.
        "clock = 60000;if (msToNextUpdate() !== 250) throw new Error('overdue work must not spin the page');",
    )))


def test_cruising_still_samples_frame_times_for_the_quality_fallback():
    _run_node("\n".join((
        CRUISE_HARNESS,
        "const FRAME_PROBE_MS = 3000;let frameProbeUntil = 0, nextFrameProbeAt = 0, slowFrameWindows = 0;",
        "let frameWindowTotal = 9, frameWindowCount = 9;const diagnostics = {quality:'full'};",
        _js_function("probeFrames"),
        "probeFrames(1000);if (frameProbeUntil !== 0) throw new Error('only while cruising');",
        "cruise = {};probeFrames(1000);",
        "if (frameProbeUntil !== 4000 || nextFrameProbeAt !== 61000 || frameWindowCount) throw new Error('no sample');",
        "slowFrameWindows = 1;probeFrames(61000);",
        "if (nextFrameProbeAt !== 76000) throw new Error('a slow result needs a prompt second look');",
    )))


def test_a_short_sample_is_enough_to_notice_a_slow_panel():
    _run_node("\n".join((
        "let frameWindowTotal = 0, frameWindowCount = 0, slowFrameWindows = 0, fastFrameWindows = 0;",
        "const diagnostics = {quality:'full', frameDrops:0};const viewport = {classList:{add(){}, remove(){}}};",
        "function renderDiagnostics() {}",
        _js_function("observeFrame"),
        # Two three-second probes at 25 frames a second, each starting afresh.
        "for (let probe = 0; probe < 2; probe++) {",
        "  frameWindowTotal = frameWindowCount = 0;for (let i = 0; i < 75; i++) observeFrame(40);}",
        "if (diagnostics.quality !== 'reduced') throw new Error('a slow panel went unnoticed');",
    )))
    # A wake for a due lyric must not judge it by the earlier frame timestamp.
    frame = _js_function("animate")
    assert "drawnAt = performance.now()" in frame and "updateLyrics(drawnAt)" in frame


def test_skipping_within_an_album_keeps_the_cover_that_is_still_loading():
    _run_node("\n".join((
        "let artworkEpoch = 3;const commits = [];",
        "const state = {playbackKey:'first', artUrl:'cover'};",
        "function commitArtworkBundle(url) {commits.push(url);}",
        _js_function("artworkRequestIsCurrent"), _js_function("stageArtworkBundle"),
        "state.playbackKey = 'second';stageArtworkBundle('cover', null, 3);",
        "if (commits.length !== 1) throw new Error('the shared cover was discarded');",
        "state.artUrl = 'other';stageArtworkBundle('cover', null, 3);",
        "if (commits.length !== 1) throw new Error('an old cover replaced a new one');",
    )))


def test_screen_does_not_dim_until_the_music_has_been_off_for_a_while():
    _run_node("\n".join((
        "let lastInteractionAt = 0, lastPlayingAt = 600000;",
        _js_function("lastAwakeAt"),
        "if (lastAwakeAt() !== 600000) throw new Error('playback must hold the dim clock');",
        "lastInteractionAt = 700000;if (lastAwakeAt() !== 700000) throw new Error('touch must hold it too');",
    )))
    assert "now - lastAwakeAt() >= DIM_DELAY" in _js_function("animate")


def test_one_lost_poll_keeps_the_shelf_but_an_outage_fails_closed():
    _run_node("\n".join((
        "let clock = 10000, lastPlaybackSuccessAt = 9000, unknown = 0;const performance = {now:() => clock};",
        "const PLAYBACK_ERROR_GRACE_MS = 8000, diagnostics = {failures:0}, state = {trackId:null};",
        "function crateProfileSignal() {return null;} function observeReceiverProfile() {}",
        "function markCrateProfileUnknown() {unknown++;} function setConnectionMessage() {} function renderDiagnostics() {}",
        _js_function("handlePlaybackError"),
        "handlePlaybackError({status:0});handlePlaybackError({status:0});",
        "if (unknown) throw new Error('a brief blip cleared the shelf');",
        "handlePlaybackError({status:0});if (unknown !== 1) throw new Error('three failures must fail closed');",
        "diagnostics.failures = 0;clock = 18000;handlePlaybackError({status:0});",
        "if (unknown !== 2) throw new Error('a long silence must fail closed');",
    )))


def test_one_skip_press_never_flips_the_record_twice():
    _run_node("\n".join((
        "let pendingManualDirection = null, pendingManualAt = 0, pendingManualProgress = 0, answer;const flips = [];",
        "function currentProgressMs() {return 5000;} function startRecordFlip(way) {flips.push(way);}",
        "function controlAction() {return new Promise(resolve => {answer = resolve;});}",
        "async " + _js_function("requestSkip").removeprefix("async "),
        "(async () => {",
        "let skip = requestSkip('previous');",
        "if (pendingManualDirection !== 'previous') throw new Error('direction unknown while waiting');",
        "startRecordFlip(pendingManualDirection);pendingManualDirection = null;answer(true);await skip;",
        "if (pendingManualDirection) throw new Error('a second flip is queued');",
        "skip = requestSkip('next');startRecordFlip('next');pendingManualDirection = null;answer(true);await skip;",
        "if (flips.join() !== 'previous,next') throw new Error(flips.join());",
        "skip = requestSkip('next');answer('unconfirmed');if (await skip) throw new Error('unconfirmed skip reported success');",
        "skip = requestSkip('next');answer(false);await skip;",
        "if (pendingManualDirection || flips.length !== 2) throw new Error('a refused skip must not flip');",
        "})().catch(error => {console.error(error);process.exit(1);});",
    )))


def test_background_refresh_keeps_the_record_someone_is_looking_at():
    _run_node("\n".join((
        "const CRATE_SPACING = 100;let crateDrag = null, shelfLaunch = null, crateRebuildPending = false, crateSection = 'a', builtCrateSection = 'a';",
        "let crateScroll = 200, crateTarget = 200, builds = 0;const item = uri => ({uri});",
        "let crateItems = ['x','y','z'].map(item), crateCards = [1,1,1], crateData = {sections:[{id:'a',items:['x','y','z'].map(item)}]};",
        "function stableSectionKey(s) {return s.id;} function crateFocusedIndex() {return Math.round(crateScroll / 100);} function layoutCrate() {}",
        "function buildCrate() {builds++;crateItems = crateData.sections[0].items;crateScroll = crateTarget = 0;}",
        _js_function("rebuildCrateInPlace"),
        "rebuildCrateInPlace();if (builds) throw new Error('an unchanged section was rebuilt');",
        "crateData.sections[0].items = ['new','x','y','z'].map(item);crateDrag = {};rebuildCrateInPlace();",
        "if (builds || !crateRebuildPending) throw new Error('rebuilt under a finger');",
        "crateDrag = null;rebuildCrateInPlace();if (crateScroll !== 300) throw new Error('lost the focused record');",
    )))


def test_shelf_wraps_without_spinning_through_the_middle_or_duplicating_pairs():
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const CRATE_SPACING=333;let crateItems=['a','b','c','d','e'], crateScroll=0;",
        *(_js_function(name) for name in ("crateMaxScroll", "snapCrate", "crateFocusedIndex", "crateDistance")),
        "assert.equal(crateDistance(4),-333);assert.equal(crateDistance(1),333);",
        "crateScroll=snapCrate(-305);assert.equal(crateFocusedIndex(),4);",
        "assert.equal(crateDistance(0),333);",
        "crateScroll=snapCrate(1640);assert.equal(crateFocusedIndex(),0);",
        "crateItems=['a','b'];assert.equal(snapCrate(-500),0);assert.equal(snapCrate(800),333);",
    )))


def test_unconfirmed_seek_keeps_receiver_time_and_reports_to_open_controls():
    _run_node("\n".join((
        "const assert = require('node:assert/strict');",
        "const state={playbackKey:'a',progressMs:750},utilityPanelOpen=true;",
        "const status={textContent:''}, $=id=>id==='controls-modal'?{hidden:false}:status;",
        "const setTimeout=()=>1,clearTimeout=()=>{},poll=()=>{};",
        "const fetch=async()=>({ok:true,status:202});",
        _js_function("showPlayerNotice"),"async " + _js_function("commitSeek"),
        "(async()=>{await commitSeek(90000);assert.equal(state.progressMs,750);assert.match(status.textContent,/not confirmed/);",
        "})().catch(error=>{console.error(error);process.exit(1);});",
    )))
