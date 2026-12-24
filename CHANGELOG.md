# Changelog

All notable changes to Spotify Circular Display are documented here. The format
follows Keep a Changelog; this project does not yet publish semantic version
numbers, so audit remediation is recorded under `Unreleased`.

## Unreleased

### Added

- Interdimensional Radio: a button in Controls pauses Spotify, closes the
  kiosk and plays a Suno playlist in a Chromium of its own, through the same
  audio output. The X, a crash or a reboot returns to Spotify, which resumes if
  the radio interrupted it. Set `radio.playlist_url` in `config.json` to show
  the button; the Suno sign-in is kept in `~/.config/spotify-radio-chromium`.
  Setup installs `spotify-radio.service` alongside the kiosk.
  Playlists longer than the 50 songs Suno first lists are loaded in full before
  playing, so the station does not drift into other people's music.
  Change playlist, on the radio screen, lists the signed-in person's Suno
  playlists and keeps the one they tap. Love and Ehhh, beside the artwork, mark
  a song; `scripts/radio_feedback.py` turns the marks into a brief, with each
  song's style and lyrics from Suno, for whoever writes the next playlist.

### Changed

- The full-size record shows through compact glass captions near the rim.
  Their tint follows the sleeve colours and gets denser for high-contrast
  covers. The Pi sets it once when each cover loads.
- After eight seconds of playback without a touch, the arrows, menu, times
  and next lyric hide.
  Tap the artwork to bring them back. The centre still plays or pauses.
- The Pi lays out at most two lyric cues and skips clock and time-bar updates
  while the controls are hidden. The progress ring stays on the label.
- The round display now shares a Library, Tracks and Controls menu. The
  new shelf, search, album details and Settings screens use the same header
  positions and touch targets. See the [play-test guide](docs/DISPLAY_PLAYTEST.md).
- Playback waits for receiver feedback. The idle shelf ignores gaps and vertical
  drags, hidden arrows wake first and a stray tap no longer jumps volume.
- Settings groups People, Lights and Device. Pairing cannot replace a household
  library with a guest link, and conflicting lighting saves preserve the draft.
- Vinyl removal includes confirmation and a short Undo window.

- Steady playback now spins the record on the graphics chip instead of redrawing
  it from the page 60 times a second, so it stays smooth when the page is busy
  and leaves the Pi's processor much less to do. The page still draws starts,
  stops, flips, twists and 33⅓ ↔ 45 changes, and hands over at the same angle.
  Add `?spin=js` to the display address to compare with the old method; the
  diagnostics panel shows which one is running.

### Added

- One WLED device can follow a Philips Hue light through Home Assistant
  (`WLED_HUE_*`). This was running on the display but had not been committed.

### Fixed

- The network watchdog reloads a stuck Wi-Fi driver when a saved network is in
  range but cannot be joined, then reboots as a last resort. Retrying alone left
  the display offline for almost eight hours.
- Voice handover checks the household link before touching the receiver, always
  starts the receiver again after a failure or interruption, retries while
  Spotify registers the restarted device, and gives the receiver back to the
  previous listener if the transfer is refused.
- The network watchdog revives a failed receiver, or one left stopped by an
  interrupted handover. Deliberate stops are left alone.
- A crate rebuild that cannot reach Spotify keeps the last good sections and
  retries after 30 seconds instead of publishing an empty library.
- The routine ten-minute event-stream recycle no longer clears the record shelf
  or resets the music browser.
- "Disable WLED" on the display keeps saved lights and tuning, and becomes
  "Enable WLED". Removing a light no longer switches paused lights back on.
- The "How to play" page has a way back to the player on the display, and the
  pairing "Open link" is hidden there so it cannot use up the one-time code.
- The record no longer runs its motor start when you come back from the shelf or
  Settings, or while a track buffers. It is kept for playback that really starts.
- The platter turns at a true 33⅓ (or 45) rpm. Time spent drawing each frame was
  being dropped, which also hid slow frames from the quality control.
- Skipping within an album while its cover loads no longer leaves the old cover.
- The screen dims five minutes after the last touch or the last music, whichever
  is later, instead of the moment a long listen is paused.
- The connection message, toasts and pairing address sit clear of the buttons
  and inside the round edge; long messages stay up long enough to read.
- Explore shows the last collection while it refreshes. Explore and Controls
  return to the player after three minutes, Settings after five.
- Sliders in Controls keep following the player after they have been touched.
- Settings text and touch targets are larger on the panel and on phones.
- The idle weather backdrop sleeps between frames instead of waking the page on
  every display refresh.
- A single slow or malformed receiver reply no longer changes the listener,
  cancels phone linking or shows a guest the household shelf. With nobody
  connected, the shelf follows the household member who listened last.
- Play, skip and queue commands that time out are reported as unconfirmed
  instead of failed, and are never sent twice.
- Recently spun and Deeper cuts are back in Explore, now private to each linked
  household account and erased when it is disconnected. History is saved at most
  every five minutes.
- Requests forwarded by a proxy with standard forwarding headers can no longer
  inherit the display's own owner access.
- Settings sign-in over plain http explains why it cannot work instead of asking
  for the token again.
- The display always keeps a live-update slot, and reloading its page reconnects
  immediately.
- Guest links describe temporary access, and phone linking problems show a
  readable page with a next step.
- A DNS or internet outage no longer reconnects a working Wi-Fi link. A dropped
  link is still retried on every check.
- The receiver is no longer restarted after an outage if it kept its session.
- Lights configured on the display after setup now start after a reboot.
- The optional GPIO button service gives lgpio a writable directory.
- `STAGED_INSTALL=1` no longer replaces the live receiver binary, units or
  systemd state; candidate files wait in `build/staged-install/`.
- The watchdog restarts a web server that stops answering for about five
  minutes, and the kiosk restarts if Chromium exits cleanly.
- One lost update no longer clears the shelf or browser; it still closes after
  three failures over eight seconds.
- Quick skips are kept instead of dropped, and a shelf refresh no longer moves
  the records under your finger.
- Long titles and artists fit the record label. Collection chips slide so the
  chosen one is always on the glass.
- Lyrics and album tracks that fail to load are tried again. Failed seeks and
  slow controls say so.
- Search clears when Explore closes and has a clear button. Its results no
  longer change underneath a tap.
- The weather backdrop retries after a failed start, and an unavailable forecast
  clears the old caption.
- Keyboard focus stays inside dialogs while they work, and Settings opens the
  section that holds an invalid value.
- A receiver that has never been paired is no longer restarted as stuck.
- Phone pairing recovers by itself when the Pi boots before the router, no longer
  shows an nginx error when Spotify is slow, and one phone cannot use up
  everyone's attempts.
- The web server can no longer modify the scripts that run as root.
- Re-running setup keeps the working Python environment until a new one is
  complete, and remembers earlier options.
- Link previews no longer use up a one-time pairing link, and guests are no
  longer asked for playback control when handover is on.
- Seek, volume, track lists and lyrics report a temporary failure instead of
  showing success or "none found".
- Stacking a record says when only part of it was queued, and two records can no
  longer interleave.
- Lyrics are also found when only the album edition differs.
- House picks can show covers without Spotify app credentials.
- Spotify rate limits are respected, and a failed catalogue sign-in no longer
  slows every request.
- Light discovery ignores misbehaving devices. Once lights are set up it sweeps
  the network only while the lights panel is open.
- A slow receiver no longer freezes the display while a Browse command runs.
- WLED strips longer than 490 LEDs are driven correctly.
- The pygame display no longer shows the wrong cover after a quick skip and back.
- The certificate hostname check works on OpenSSL 3.0.
- The display no longer waits for the network before starting.

### Changed

- Routine updates use `git merge --ff-only` instead of `git reset --hard`, which
  discarded the Pi's own audio settings.

### Added

- `DATA_DIR` keeps the Vinyls collection and House picks outside the release
  directory across upgrades.
- Setup explains how to turn on the kernel memory controller when the service
  memory limits have no effect.
- Weather-driven idle backdrops. `GET /api/weather/backdrop` returns the next
  24 hours of Open-Meteo values for Selby (configurable under `weather` in
  `config.json`): weather code, temperature, wind, gusts, rain rate and chance,
  cloud, visibility and sunrise/sunset. The idle shader is generated from those
  numbers instead of presets: the weather type picks one of seven
  gradient-backdrop styles (sky, flow, falling columns, ripples, mist, swirl,
  crescent moon) and wind, rain rate, cloud and
  temperature continuously set its speed, turbulence, slant, density, contrast
  and palette. Awake, it plays the hour now and then three-hour windows for a
  minute each, gliding parameters within a shader and cross-fading between
  shaders on the one capped WebGL context; standby shows only the hour now.
  Forecasts are cached for 30 minutes, back off after failures and serve stale
  for up to six hours; without one the existing blue-sky clouds remain.
  Looks were then toned down: narrower palettes, lower contrast and warp and
  slower motion throughout; drizzle is a low grey sky. Hot sunshine replaces
  the sunburst with `heat`, a shader written for the display in the vendored
  runtime: soft bloom and slow rays from a sun just beyond the frame, a deep
  blue sky warming to a golden horizon, and rising heat shimmer, all
  strengthening with temperature.
  A discreet two-line caption on the idle screen names the window being
  shown: time (or "Now"), condition and temperature, then wind speed and
  compass direction, gusts, rain (or snow) chance and rate. The forecast now
  carries an optional wind direction; a missing value never reads as north.

- WLED hostnames are resolved once and cached, not on every datagram.
  `socket.sendto()` given a name resolves it through getaddrinfo on each call,
  so an mDNS device like `lamp.local` cost 30 lookups a second at
  `play_fps`. The address is now cached for five minutes, re-resolved whenever
  a send fails (so a DHCP move or the nightly router reboot is picked up
  without restarting the service), and a lookup failure keeps serving the last
  known-good address rather than blacking out a light that is still reachable.
  Literal IPs are never looked up at all.


- The artist shelf: while a record plays, the pinch-out tracklist grows a
  rail of mini-sleeves — the playing artist's other albums. Tap a sleeve to
  flip the modal to that record's tracklist (back chevron returns), then
  **Put it on** (play it), tap any row (play it from that track), or
  **Stack next** (queue the whole record on the receiver, in order, via
  go-librespot's `/player/add_to_queue`).
  - Server: `GET /api/artist/albums` (the playing artist's other records,
    from the existing six-hour artist cache, excluding the record on the
    platter), `POST /api/artist/play` and `POST /api/control/queue`. All
    three validate against that bounded shelf — plus current-album tracks
    for the queue — so none of them opens an arbitrary catalogue proxy;
    `/api/album/tracks` accepts shelf albums under the same rule.
  - The mock display fixture grows a second Test Pressings record, an
    album-aware tracklist stub and a `/__mock/queued` capture so the whole
    flow is exercisable in local browser checks.

### Changed

- Crate, Explore music and Controls now share a static album-coloured mesh
  backdrop, using distinct hues from the existing 24×24 artwork sample.
  The gradient-backdrops CSS recipe uses OKLab with an older-browser fallback,
  darkens colours for legibility and restores a neutral mesh for missing art.
  The idle shelf adds a blue sky with flowing, evolving white clouds capped at
  378×378 and 30 draws/second. It releases its WebGL context during playback,
  menus, hidden tabs and reduced motion; sustained slow frames reduce
  it to 270×270 at 15 draws/second, then a static fallback. `?ambient=off`
  disables it. The browser and controls retain the static album mesh.
  Standby keeps dim 216×216 clouds at 12 draws/second behind the clock, with
  an 180×180 / 8 fps pressure fallback. Maximum cloud wind and 3.2× animation speed make movement visible within
  a few seconds while retaining the same rendering and memory caps.

- Panel performance and memory pass for the 1 GB Pi:
  - All outbound HTTP (Spotify API, LRCLIB, the go-librespot loopback, WLED
    probes) now shares one process-wide pooled keep-alive session, ending the
    per-call TCP/TLS setup and socket churn from the 1s playback monitor.
  - Recent-spins persistence is batched: in-memory updates land immediately,
    the SD card sees at most one atomic write per 30 s interval plus one flush
    on shutdown or SIGTERM (a failed write stays dirty for retry).
  - Parsed configuration is cached keyed by the file's (mtime, size); atomic
    config writes always change the key, so edits are picked up without
    explicit invalidation.
  - Each SSE stream now has a hard lifetime cap (default 600 s,
    `SSE_MAX_LIFETIME_SECONDS`); EventSource auto-reconnects, so a half-dead
    socket can never pin one of the bounded stream slots forever.
  - In-memory user tokens and per-profile generations/crate caches are swept
    once their profile leaves the config or the token expires, keeping the
    dicts bounded over months-long uptimes.
  - The kiosk reconnects to the event stream with jittered exponential
    backoff (2 s → 60 s, reset on a clean open) instead of a flat 30 s.
  - The backlight controller stretches the write cadence for repeated
    identical at-rest writes (up to 1 s apart) and snaps back instantly on
    any set(), error or disconnect; ramp steps are never delayed.
  - The network watchdog backs off exponentially between consecutive
    stuck-receiver restarts (15 s → 300 s cap) so a receiver that refuses to
    re-join is not kicked every check interval; the backoff resets once a
    session is observed again.
  - systemd memory policy: go-librespot is strongly protected from the OOM
    killer (`OOMScoreAdjust=-500`), WLED is sacrificed first
    (`OOMScoreAdjust=500`), and the server (350 MB) and kiosk (600 MB) get
    `MemoryHigh` throttles so Chromium is pushed into reclaim before the
    receiver is at risk. The throttles need the host's memory cgroup
    controller: Pi firmware disables it on ≤1 GB boards, so add
    `cgroup_enable=memory` to `/boot/firmware/cmdline.txt` and reboot to arm
    them (private operator acceptance notes); the OOM-score ordering works
    regardless.
  - Chromium launches with a 192 MB old-space cap, GPU rasterization, and
    background networking disabled; Waitress serves with 10 threads.
  - The boot groove sweep and crate floor reflection are now opt-in
    (`?boot=1`, `?reflect=1`) instead of default-on.

### Removed

- The animated lava-blob backdrop behind the record crate (four composited
  ~840 px blobs plus hue-bucket palette analysis) is replaced by one static
  accent-tinted radial field. Every animated `blur`/`backdrop-filter` is
  gone: the tracklist defocus is now a static opacity scrim over the frozen
  platter, which stays a cached layer at 60 fps.
- The progress ring's 60 tick marks and background track — identical every
  frame — are pre-rendered to an offscreen canvas once per accent change
  and blitted; the per-interval redraw now paints only the progress arc,
  leading dot and pause glyph. The passed-ticks glow effect went with the
  old per-frame path.
- Lyric rows are recycled from a pooled set of divs instead of an innerHTML
  teardown/rebuild per track.
- Montserrat is down to the latin subset only; cyrillic, cyrillic-ext,
  vietnamese and latin-ext faces were dropped so the kiosk never decodes or
  caches script subsets the English UI never uses.

### Changed

- The standby clock is now a large digital face: 232px mixed-weight Montserrat
  time with an accent-glow colon, a spaced date line, and the minute tick ring
  retained as a frame with the current minute lit in the album accent. Still
  one canvas redraw per minute.

- While the receiver has no session at all, the idle shelf now stays on the
  most recently authenticated household profile indefinitely (owner request)
  instead of reverting to generic House picks. Guests never persist this way,
  and an active but unlinked listener still sees House picks only.

### Fixed

- Swipe skip direction now follows carousel convention: swipe left skips to
  the next track, swipe right returns to the previous one (live feedback was
  that the restored right-for-next mapping was backwards).
- The network watchdog now probes real name resolution instead of trusting
  route presence, so router reboots that leave a dead uplink behind are
  detected; it also restarts go-librespot whenever the network is up but the
  receiver has abandoned its Spotify session (permanent reconnect give-up
  observed after the 2026-07-19 03:02–10:03 outage left casting dead).

### Security

- Added an explicit owner boundary for private library data, OAuth management,
  WLED administration and detailed diagnostics while retaining local Spotify
  Connect playback.
- Added canonical-origin, exact-callback, state-bound PKCE OAuth; one-use guest
  linkage; expiring grants; and generation-safe disconnect/cache invalidation.
- Isolated library grants by immutable Spotify account ID and bound selection,
  pairing, private fetches, cache publication and launches to the active
  receiver's opaque epoch. Unknown listeners now receive House picks only.
- Added request validation, body/rate bounds, browser-origin checks and security
  response headers, including bounded public SSE clients and auth `no-store`.
- Replaced direct configuration writes with locked, permission-restricted atomic
  updates that refuse to overwrite malformed or unreadable configuration.
- Restricted HID backlight writes to requests whose peer and literal Host are
  loopback; raw HID fields are not exposed through HTTP.

### Fixed

- Prevented playback poll, artwork/palette, tracklist and pointer-cancellation
  races in the kiosk.
- Corrected stale/failed artwork fallback, signed CSS artwork URLs, empty crate
  account transitions and tracklist/modal background inert state.
- Corrected inactivity dimming and stopped high-rate rendering while dimmed,
  idle or settled paused.
- Corrected WLED pause/idle/error state handling and smoothed spin transitions.
- Corrected Pi 5 GPIO, runtime-state, watchdog, service identity and startup
  assumptions.
- Corrected systemd single-path rendering so `WorkingDirectory` and path-unit
  directives pass target parsing while paths containing spaces remain valid.
- Enabled graphical user services from `default.target` because Raspberry Pi OS
  does not consistently activate `graphical-session.target`, preventing a
  post-reboot kiosk outage.
- Rebuilds the locked virtual environment during setup so generated console
  launchers cannot retain a stale absolute path after a versioned-directory
  move and unpinned packages cannot survive an install.
- Preserves go-librespot's authenticated `state.json` as well as its newer
  optional `credentials.json` during a staged receiver upgrade.
- Treats both the legacy single-device `wled.host` shape and the newer device
  list as configured when selecting boot/cutover activation.
- Prevented setup from stopping the running legacy receiver or deleting the
  running system-kiosk unit before the controlled cutover.
- Added a staged installer mode that preserves boot service selection,
  graphical-session links, Wi-Fi and display power policy, and stopped
  rewriting an existing Raspotify configuration unless fallback is requested.
- Reworked the Pygame fallback so network operations and artwork loading cannot
  block or overwrite newer render state.
- Corrected LRC fractional timestamp parsing and same-track previous animation.
- Made malformed receiver/config section shapes degrade safely instead of
  producing server errors.
- Corrected the Waveshare touchscreen's inverted absolute axes with an
  exact-device libinput calibration rule rather than browser-coordinate hacks.
- Restored single-finger track swipes after touch calibration by preserving the
  panel's physical left/right transport mapping and ignoring normal bubbled
  pointer-capture transfers instead of treating them as cancelled contacts.
- Smoothed hardware-backlight idle and wake transitions with fine HID
  interpolation while retaining ten-point user settings, the first-contact
  ceiling, total transition time and conservative physical power limit.

### Added

- Server-sent playback update notifications with polling fallback.
- Local diagnostics and adaptive browser quality controls.
- Bounded artwork/metadata/lyrics/palette caching and graceful offline state.
- Three-finger, ramped physical Waveshare backlight control with USB
  re-enumeration recovery and an 80% conservative physical cap.
- Per-device WLED reverse, phase, brightness and gamma plus atomic schema-v1
  runtime diagnostics.
- Demand-gated, single-flight WLED LAN discovery with a 512-probe ceiling and
  TTL cache instead of continuous background subnet sweeps.
- Accessible keyboard controls, modal focus management and reduced-motion
  transitions.
- Receiver-aware multi-profile crates with saved albums, playlists and a
  top-listening **Your rotation** section, plus human-typeable phone pairing.
- Repository validation scripts, regression tests, security documentation and a
  staged Pi deployment/rollback guide.

### Changed

- Production serving uses a threaded WSGI server instead of Flask's development
  server.
- Runtime files use a dedicated `/run/spotify-display` directory.
- WLED uses path-aware dormant activation; GPIO and legacy receiver fallback are
  explicitly opt-in.
- Systemd units are rendered for the real graphical user, install path and port;
  the kiosk runs in the graphical user manager and waits for web readiness
  without requiring the Spotify receiver to be healthy.
- Dependencies are hash-locked and receiver/bootstrap downloads are checksum
  pinned to the reviewed release set; pytest tooling has a separate hashed lock
  and opt-in target installation.

### Deployment note

- Repository validation and deterministic 1080×1080 browser checks are complete.
  The staged Pi release and reboot passed service, HID backlight, WLED,
  security, visual and thermal gates. Physical touch/audio, real playback,
  GPIO, router-outage and long-soak checks remain explicitly recorded in
  private operator acceptance notes.

Detailed issue mapping and verification evidence are in
[`docs/REMEDIATION.md`](docs/REMEDIATION.md).
