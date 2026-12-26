# Spotify Circular Display

A 1080 x 1080 vinyl-inspired Spotify Connect display for Raspberry Pi. Album
art becomes a spinning record with procedural labels, grooves, progress,
lyrics, a browsable record crate, synchronized WLED lighting and physical
multi-touch controls.

Spotify Connect playback remains zero-configuration: a guest selects **Pi
Display** in Spotify and the screen follows their music. OAuth is optional and
is used only to link the active listener to a private crate. Linked profiles
coexist; changing Spotify Connect user changes the crate instead of exposing
the last account that authorized the display.

<p align="center">
  <img src="demo.gif" alt="Spotify Circular Display demo" width="400">
</p>

| The Crate | The Pressing | 45 Mode |
|:--:|:--:|:--:|
| <img src="screenshots/record-shelf.png" alt="Record crate" width="270"> | <img src="screenshots/the-pressing.png" alt="Procedural record label" width="270"> | <img src="screenshots/45-mode.png" alt="45 RPM single mode" width="270"> |
| Browse saved and curated records | Artwork-derived labels and colour | Conservative single/EP detection |

## Highlights

- A shared **Library · Tracks · Controls** menu on the playing record.
  Browse a shelf, grid or zoomable mosaic and search across the whole library.
- A shared **Vinyl** collection with edition notes and reversible removal.
- **Settings** for people, lighting and device health, with a touch keyboard on
  the display and native fields on your phone.
- 33⅓/45 RPM rotation on the graphics chip, with four-second motor ramps, artwork flips,
  return-to-zero pause and frame-time-based quality reduction.
- Single-, two- and three-finger gestures for skip, pause, seek, volume, crate,
  tracklist and hardware display brightness.
- Versioned artwork/palette loading, server-sent playback signals and a
  non-overlapping polling fallback that preserves the last valid state through
  brief outages.
- Synced LRCLIB lyrics with bounded caching, correct fractional LRC timestamps,
  offsets, multiple timestamps and explicit loading/error states. Another
  edition of the same song is used only when its length matches within two
  seconds.
- A receiver-aware, bounded private/house record crate and album track picker.
- WLED rendering at vinyl speed with smooth pause ramp, failure grace, bounded
  configuration and per-device direction, phase, brightness and gamma.
- Owner-approved Spotify pairing with exact receiver binding, OAuth state,
  PKCE, one-use links, isolated household profiles and optional expiring guest
  access.
- An idle-screen shader backdrop generated from the next 24 hours of forecast
  values (Selby by default): wind sets its pace and turbulence, rain rate its
  darkness and density, cloud cover how much sky is hidden.
- Hidden diagnostics (`D` or `?diag=1`) for browser timing, transport, receiver,
  crate, WLED, lyrics, temperature, load and disk state.
- Reduced-motion, keyboard, semantic-control and modal focus support.
- A repaired low-rate Pygame fallback for systems that cannot run Chromium.

## Controls

During playback the menu, arrows, times and next lyric hide after eight
seconds without interaction. Tap the open artwork to bring them back.
The centre tap, swipes and multi-touch gestures keep working throughout.

| Input | Action |
|---|---|
| Library | Browse sleeves and playlists, search and inspect a record |
| Tracks | Browse the playing album, choose a track or see more by the artist |
| Controls | Transport, seek, volume, supported screen brightness and Settings |
| Centre sleeve on the idle shelf | Play the selected record or playlist |
| Center tap / Space | Play or pause |
| Left/right arrow, horizontal swipe or arrow key | Previous/next. A tap on a hidden arrow reveals it first |
| Two-finger twist | Seek; one full turn is 60 seconds |
| Two-finger vertical drag | Playback volume |
| Two-finger tap | Play or pause |
| Pinch in | Open the record crate (tap the parked mini-cover, press Escape, or wait for the timeout to close it) |
| Pinch out | Open the current album tracklist |
| Tap a sleeve on the tracklist's artist shelf | Browse another record by the playing artist — put it on, start it at any track, or stack it next in the queue |
| Three-finger vertical drag | Hardware panel brightness |
| `D` | Toggle diagnostics |
| Escape | Close the active modal, tracklist or crate |

The compositor must deliver native multi-touch pointer events. See
[TROUBLESHOOTING.md](TROUBLESHOOTING.md) if gestures arrive as a single mouse
pointer.

### Library and playback

On the idle shelf, slide to a record and tap the centre sleeve labelled
**Tap to play**. In **Library**, a tap opens a preview and playback continues.
Choose **Play album**, **Play playlist** or an album track to start it.
**Add to queue** appends album tracks in order. Browse playlist tracks in Spotify.
If the receiver takes time to respond, the display waits for a playback update.
Check Spotify before retrying an unconfirmed request.

**All** puts recommendations first. **For you** includes personal mixes and
weekly playlists. **Vinyl** is the shared [physical collection](docs/VINYLS.md).
**More** opens other collections, **Surprise me** and the layout switcher.
Recent listens and deeper cuts come from each linked household account's own
history on this display. Guest and unlinked plays stay out of that history.

Use the magnifying glass to search titles and artists across collections.
Matching records appear above the on-screen keys. Tap one or choose
**Show results**. Unaccented spellings work, including "Bjork" for "Björk".
Adding a physical record uses a separate Spotify search.

**Shelf** centres one sleeve, **Grid** shows labelled rows and **Mosaic**
lets you drag or pinch around a collection. In Mosaic, use **+ / −** to zoom
and **Centre** to return to the middle. Reduced Motion keeps covers equally
sized and removes coasting. See [motion notes](docs/WATCH_GRID_MOTION.md).

In **Controls**, drag horizontally to change volume or screen brightness,
or use **− / +** for five-point volume steps or ten-point brightness steps.
A single tap on a level track leaves
the value alone. The song's seek bar still accepts a direct tap.

## Longplay

The [Longplay panel guide](docs/LONGPLAY.md) covers the opt-in circular interface, shelf notes, cue dial, Stack, Time finder, switching players and offline tests.

## Architecture

```mermaid
flowchart TD
    spotify["Spotify app"] -->|"Spotify Connect"| receiver["go-librespot"]
    receiver -->|"loopback state, username and control API"| server["Waitress + Flask"]
    server -->|"HTML, API and SSE"| kiosk["Chromium kiosk"]
    server -->|"bounded metadata/lyrics requests"| external["Spotify API / LRCLIB"]
    server -->|"safe HID reports"| panel["Waveshare backlight"]
    server --> state["/run/spotify-display"]
    server --> wled["WLED renderer"]
    wled -->|"UDP DRGB"| strips["Up to 16 WLED devices"]
    buttons["Optional Pi 5 GPIO buttons"] --> server
```

The primary playback path is local. The old Raspotify event file is supported
only as an explicitly installed legacy fallback. Browser playback updates are
normally signalled by `/api/events`; a 2-second single-flight poll takes over if
SSE is unavailable.

## Trust model

The project is a home-LAN appliance, not an Internet-facing service.

- Public LAN routes expose now-playing state and intentional playback controls.
- Private crate data, OAuth administration, WLED configuration and detailed
  diagnostics require the loopback kiosk or owner authorization.
- A remote owner can authenticate with `Authorization: Bearer`,
  `X-Owner-Token`, or `POST /api/auth/owner` when `OWNER_TOKEN` or
  `security.owner_token` is configured. Once `public_base_url` is HTTPS, signing
  in to `/owner` over plain http from another device is refused, because browsers
  discard the secure cookie. Use Settings on the display itself.
- Browser mutations enforce same-origin checks and bounded rate limits.
- Do not port-forward the Flask/Waitress port. Use HTTPS and one configured
  public origin for any remote OAuth callback.

See [docs/SECURITY.md](docs/SECURITY.md) for the full boundary and
[docs/REMEDIATION.md](docs/REMEDIATION.md) for the audit implementation record.

## Hardware

| Component | Recommended |
|---|---|
| Computer | Raspberry Pi 5, 4 GB+, 64-bit Raspberry Pi OS |
| Display | Waveshare 7inch 1080 x 1080 HDMI Round |
| Touch/backlight USB | `0712:000a` Waveshare controller |
| Audio | HDMI audio or a USB DAC |
| Lighting | Optional WLED/WS2812 strip or bar |
| Buttons | Optional momentary GPIO buttons |

Raspberry Pi 5 has no built-in analogue audio jack. The browser renderer is the
primary mode; `display.py` is a deliberately simpler fallback.

The supplied backlight policy is conservative for the existing 3 A
installation: logical 0–100 maps to at most 80% physical output. Public
brightness choices remain ten-point values, while startup, reconnect, idle and
wake transitions interpolate through one-point HID steps. If
USB over-current or touch reconnection appears in `dmesg`, power the panel from
its dedicated input or use a correctly detected Pi 5 5 A supply.

## Installation

### 1. Configure Spotify metadata access

Create an application in the Spotify Developer Dashboard, then:

```bash
git clone https://github.com/nonlineartom/spotify-circular-display.git
cd spotify-circular-display
cp config.example.json config.json
chmod 600 config.json
```

Set `client_id` and `client_secret` in `config.json`. These application
credentials enrich metadata and album tracklists; guests do not log in to play
music. A listener authorizes separately only if they want their own playlists,
saved albums and top-listening rotation on the display.

### 2. Install the candidate on the Pi

```bash
chmod +x setup.sh
INSTALL_TEST_DEPS=1 ./setup.sh
```

`INSTALL_TEST_DEPS=1` adds hash-locked pytest dependencies and Node.js so the
full release gate can run on the appliance; they consume disk only and are not
loaded by production services. Omit it for a minimal install after an already
validated release. By default setup installs and enables candidate units but
does not reboot or stop the running receiver/kiosk. On an existing appliance,
use `STAGED_INSTALL=1`: it collects the candidate receiver and units in
`build/staged-install/` and leaves the live ones, service enablement, Wi-Fi
settings and display power policy alone until the documented cutover.

### 3. Validate before reboot/cutover

For an audited install, run:

```bash
bash scripts/validate.sh
sudo systemd-analyze verify \
  /etc/systemd/system/go-librespot.service \
  /etc/systemd/system/spotify-display.service \
  /etc/systemd/system/spotify-network-watchdog.service \
  /etc/systemd/system/spotify-wled.service \
  /etc/systemd/system/spotify-wled.path
sudo reboot
```

The validation script automatically uses `venv/bin/python` when setup has
created it. It compiles Python, runs the regression suite, checks project shell
scripts and embedded JavaScript, and renders every service/path/tmpfiles
template. Follow [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) instead of rebooting
immediately when upgrading a live installation.

The installer:

- verifies the go-librespot v0.10.8 archive and pip bootstrap checksums
- installs the hash-locked Python environment from `requirements.lock`;
- optionally installs the separately hash-locked release-test toolchain;
- merges credentials without replacing existing WLED/security settings;
- renders hardened system services for the actual user, path and port;
- installs the Chromium or Pygame graphical user service;
- creates the shared `/run/spotify-display` runtime directory;
- installs exact-device HID permissions and libinput touch calibration for the
  Waveshare panel;
- enables cheap path activation for optional WLED;
- hardens NetworkManager recovery without killing unrelated desktop processes;
- leaves GPIO and Raspotify disabled unless explicitly requested.

Useful installer options:

```bash
ENABLE_GPIO_BUTTONS=1 ./setup.sh       # buttons are wired
DISPLAY_BACKEND=pygame ./setup.sh      # lightweight renderer
DISPLAY_PORT=5050 ./setup.sh           # non-default HTTP port
TOUCH_ROTATION=0 ./setup.sh            # panel mounted opposite the default 180 degrees
INSTALL_TEST_DEPS=1 ./setup.sh         # pytest + Node release gate
STAGED_INSTALL=1 ./setup.sh            # stage files only; live services untouched
DATA_DIR=/home/pi/spotify-display-data ./setup.sh  # keep records and House picks across releases
```

Setup remembers `DATA_DIR`, `DISPLAY_BACKEND`, `DISPLAY_PORT`,
`ENABLE_GPIO_BUTTONS` and `TOUCH_ROTATION` in `/etc/spotify-display/install.env`;
pass an option again only to change it. The Python environment is rebuilt only
when `requirements.lock`, the Python version or the directory changes.

The known `0712:000a` Waveshare controller reports both touch axes opposite the
panel's normal mounting, so setup defaults `TOUCH_ROTATION` to `180`. Accepted
values are `0`, `90`, `180` and `270`; the installer converts the selected
orientation to an exact-device libinput calibration matrix. Reconnect Touch USB
or reboot after changing it so the compositor re-adds the device.

Raspotify fallback installation is deliberately opt-in and requires the
operator to provide the expected installer checksum.

Read [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) before upgrading a running Pi; it
contains staged rollout and rollback instructions.

The audited 2026-07-10 Pi 5 rollout, reboot evidence, rollback events and
remaining hands-on checks are recorded in
private operator acceptance notes.

## Services

| Unit | Role |
|---|---|
| `go-librespot.service` | Spotify Connect receiver and audio |
| `spotify-display.service` | Waitress/Flask API and web assets |
| `spotify-kiosk.service` | Chromium graphical user service |
| `spotify-pygame.service` | Alternative graphical user service |
| `spotify-radio.service` | Interdimensional Radio; replaces the kiosk until it is closed |
| `spotify-network-watchdog.service` | Debounced link, receiver and web-server recovery |
| `spotify-wled.path` | Activates WLED when configuration changes |
| `spotify-wled.service` | Optional LED renderer; exits at once while WLED is off |
| `spotify-buttons.service` | Optional non-root Pi 5 GPIO handler |

Common diagnostics:

```bash
curl -i http://127.0.0.1:5000/api/health
curl -i http://127.0.0.1:5000/api/now-playing
sudo systemctl status spotify-display go-librespot spotify-wled
sudo journalctl -u spotify-display -u go-librespot -u spotify-wled -n 200 --no-pager
```

The kiosk units live in the graphical user's systemd manager:

```bash
systemctl --user status spotify-kiosk
systemctl --user restart spotify-kiosk
```

## Receiver-aware crates and pairing

Playback needs no OAuth. The Connect receiver and Spotify Web API are separate
security domains, so the receiver cannot silently provide a listener's library
token. Each listener therefore completes one explicit pairing while their
account controls Pi Display's authenticated receiver session. The server binds
the receiver's exact Spotify user ID to the immutable Web API
[`account_id`](https://developer.spotify.com/documentation/web-api/reference/get-current-users-profile),
then automatically selects that isolated grant on later handoffs.

To enable pairing, use one HTTPS origin for both the display and callback, and
register that exact callback with Spotify:

```json
{
  "public_base_url": "https://display.example",
  "redirect_uri": "https://display.example/callback",
  "guest_session_hours": 12,
  "security": {
    "owner_token": "GENERATE_A_LONG_RANDOM_TOKEN"
  }
}
```

Generate a token with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`.
`config.json` must remain mode `0600`.

Open the gear in **Controls**. **People** lists linked libraries, pairing and
guest access. **Lights** holds the sync switch and individual light settings.
**Device** shows service health and touch shortcuts. QR codes are generated
locally. Pairing success is tied to the link on screen. To invite a guest,
have them first select Pi Display in Spotify. The server protects an existing
household profile against conversion to a temporary guest. Disconnecting a
profile also removes that listener's local history.
Remote owner access remains subject to the configured owner authentication and
LAN HTTPS policy; the display itself is the primary settings entry point.

When an unlinked account controls the receiver, the crate shows only House
picks and a one-use, ten-minute URL to type into that listener's phone. The
link is bound to the current receiver epoch; changing Connect user invalidates
it. An owner can also mint the link while that listener remains active. Prefer
doing that through an SSH session on the Pi so the HTTPS proxy does not expose
owner APIs:

```bash
ssh pi@display.local \
  'curl -sS -X POST http://127.0.0.1:5000/api/auth/pairing'
```

Consuming the URL permits exactly one OAuth initiation within five minutes.
The Spotify account being authorized must match the account currently
controlling the receiver. By default this creates a persistent household
profile: it returns automatically on later Connect handoffs and remains until
it is disconnected, Spotify revokes it, or its six-month reauthorization is
due. Other linked profiles remain isolated and intact. Owner status lists
redacted profile metadata, and an owner can disconnect the active profile or
pass an `account_id` to `POST /api/auth/disconnect`.

For a genuinely temporary visitor, the owner can explicitly request a bounded
guest link; these grants expire after 12 hours by default
(`guest_session_hours` is bounded to 1–168):

```bash
ssh pi@display.local \
  "curl -sS -X POST -H 'Content-Type: application/json' \
  --data '{\"profile_kind\":\"guest\"}' \
  http://127.0.0.1:5000/api/auth/pairing"
```

The crate uses playlists, saved albums and a deduplicated **Your rotation**
derived from the listener's medium-term top tracks. Spotify's Web API does not
expose the Spotify Home screen, so it cannot reproduce the app's exact Home
recommendations. [Development Mode apps](https://developer.spotify.com/blog/2026-02-06-update-on-developer-access-and-platform-security)
currently support at most five newly authorized users; add intended listeners
in the Spotify dashboard. Spotify [refresh grants](https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration)
also require reauthorization after six months, and an expired grant safely
falls back to House picks until it is linked again.

The last authenticated receiver session remains selected while playback is
stopped so its listener can choose the next record from the crate. For a shared
venue, use explicit guest links for visitors and disconnect household profiles
that should no longer remain available. A brief receiver stall (about six
seconds) keeps the current listener. After a longer outage or a session
disconnect, the idle shelf deliberately shows the household member who listened
last, or the most recently linked one after a restart. Guest libraries are never
shown this way.

The TLS reverse proxy **must** preserve the public Host header (for nginx,
`proxy_set_header Host $host`) and should allow only `/pair/`, `/join`,
`/login`, `/callback` and `/connect` for the phone flow. Do not proxy `/api/`
unless remote administration is a deliberate, separately tested choice: a
proxy that sends its backend Host as `127.0.0.1` without any `X-Forwarded-*`,
`Forwarded` or `Via` header is indistinguishable from the trusted local kiosk. Verify the public origin returns 401 or 404—not 200—for
`/api/auth/status` without an owner token.

An auditable LAN-only nginx implementation is included at
[`deploy/nginx/spotify-display-lan-https.conf.template`](deploy/nginx/spotify-display-lan-https.conf.template).
It binds one RFC1918 address (never a wildcard), admits one RFC1918 client
subnet, proxies Waitress only over loopback, exposes only the five phone routes
and Montserrat font assets, and returns 404 for every `/api` route. It has no
HTTP listener, ACME client, tunnel or WAN path. Follow the staged procedure in
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md#4a-lan-only-https-pairing-ingress);
rendering is the default and live activation always requires an explicit
`--activate`.

## Home Assistant voice handover

The separate voice bridge in the household Home Assistant repository sends
**resume Spotify on the Pi Display** through `scripts/resume_spotify.py`.
It restores the explicitly configured household receiver login when another
listener last used Connect, then calls the owner-only
`POST /api/playback/transfer` endpoint. The endpoint transfers the existing
Spotify session with `play: true` and confirms its destination; it does not
start a new album or replace the queue. Guests can continue to cast normally.

This feature is opt-in through `config.json`:

```json
"spotify_handover": {
  "account_id": "YOUR_LINKED_HOUSEHOLD_ACCOUNT_ID",
  "receiver_credentials_file": "/home/admin/spotify-display-data/voice-receiver.json"
}
```

The credentials file contains the matching receiver's `credentials` object
from `go-librespot/state.json`, provisioned while that account is connected.
Keep it outside the release directory with mode `0600`; never commit it.
The helper first asks `POST /api/playback/transfer/preflight` whether the
household link can work, so an expired link never interrupts whoever is
listening. It preserves the receiver device ID and volume, backs up its previous
state beside that file, and restores it if the login fails or Spotify refuses
the transfer. The appliance user needs passwordless permission to stop, start
and `reset-failed` `go-librespot.service`. If the helper is killed part-way, the
network watchdog starts the receiver again. The helper currently targets the
standard loopback display port, 5000.

The linked profile needs `user-read-playback-state` and
`user-modify-playback-state`. Enabling this setting includes those scopes at
its next pairing. Existing grants that already have both scopes need no new
login. A Spotify-revoked grant or receiver credential still requires pairing
again; temporary connectivity failures do not erase saved receiver credentials.
A receiver logged in as an unlinked guest correctly shows House picks even
when a different household profile remains saved.

## Idle weather backdrops

With no record playing, the idle screen draws one capped WebGL backdrop from
`static/vendor/gradient-backdrops.js` (378×378, 30 draws/second; 270×270 at
15 under sustained frame pressure, then a static fallback). It is generated
from the forecast's measured values rather than picked from presets.

`GET /api/weather/backdrop` returns the next 24 hours from
[Open-Meteo](https://open-meteo.com/) (no API key): WMO weather code,
day/night, temperature, mean wind, gusts, wind direction, precipitation (mm/h), precipitation
chance, cloud cover, visibility and the hours holding sunrise or sunset. The
server fetches at most every 30 minutes, backs off five minutes after a failure
and keeps serving the last good forecast for six hours. Only the configured
coordinates are sent.

`static/idle-backdrop.js` lets the weather type choose a shader that can
depict it, then sets that shader's parameters from the numbers. Palettes keep
neighbouring colours close in lightness, contrast and turbulence stay low and
motion is slow, so every look remains a quiet backdrop:

| Weather | Shader | Driven by the values |
|---|---|---|
| Clear to overcast day | sky | cloud cover → coverage and greyness; wind → drift, streaks and speed |
| Hour of sunrise / sunset | sky, dawn or dusk palette | cloud mutes the colour; wind drives drift |
| Clear, ≥20 °C | heat (the display's own shader): light raying from a sun just off the edge over a golden, shimmering horizon | heat → bloom, rays, shimmer and warmth; cloud → faint wisps; wind → pace |
| Rain by day | liquid flow | rain rate → darkness, contrast and scale; wind → warp and speed |
| Downpour (≥4 mm/h) | falling columns | rain rate → more, crisper columns; wind slants them |
| Drizzle | low grey sky | wind → drift and speed |
| Rain at night | ripples | rain rate → ring count, depth and glow; wind → speed |
| Snow / snowy night | pale columns / snowy night sky | snowfall → density; wind slants and drifts |
| Fog or visibility <1 km | misty ridges | visibility → haze; wind → drift; sun only by day |
| Gusts ≥50 km/h | swirl | wind → twist and speed; cloud and rain chance darken it |
| Thunder | dark turbulent flow | rain rate → contrast; wind → speed |
| Clear night | crescent moon | cold → frosty palette and brighter rim |
| Cloudy night | night sky | cloud cover → coverage; wind → drift |

While the screen is awake and idle it opens on the hour now, then plays
through the day in three-hour windows (the worst weather and strongest wind in
each) for a minute apiece. When the shader stays the same, speed, palette and
parameters glide over about five seconds; a new shader cross-fades on the same
WebGL context. Standby behind the clock shows only the hour now. A small two-line caption
between the bezel and the section chips names what the backdrop is showing,
for example `NOW · RAIN · 9°` over `Wind 30 km/h SW · gusts 55 · rain 95% ·
3.2 mm/h`; later windows show their time span instead of "Now". It hides in
standby, during playback and without a forecast. Without a
forecast it keeps the blue-sky clouds; `?ambient=off` disables the shader
entirely. Diagnostics show the current shader and the values behind it.

To use another place, or to turn the forecast off, add to `config.json`:

```json
"weather": {"name": "York", "latitude": 53.959, "longitude": -1.0815, "enabled": true}
```

Set `latitude` and `longitude` together; if either is missing the default
location is used. `name` is optional and is only a label.

The mock display (`scripts/run_mock_display.py`) serves a scripted day of
windy rain, light rain, overcast, dusk, a clear night, night fog, dawn and sun.

## Hardware backlight

Three-finger vertical drag controls the real backlight on the exact
`0712:000a` Waveshare controller. The backend discovers its current hidraw node,
accepts no raw HID input through HTTP, limits physical brightness, serializes
writes and rediscovers after USB re-enumeration. Idle lowers both pixels and
backlight; the first touch restores the active setting without activating a
control underneath.

The policy lives in `config.json`:

```json
"backlight": {
  "enabled": true,
  "initial_percent": 100,
  "idle_percent": 10,
  "safe_max_percent": 80,
  "ramp_interval_ms": 150,
  "retry_interval_seconds": 2
}
```

`ramp_interval_ms` retains its original meaning as the duration for each ten
logical percentage points. The controller divides that interval into one-point
substeps (15 ms with the default), preserving the established transition time
and power slope without visible brightness jumps.

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for the report format, permissions
and power diagnostics.

## WLED

In **Settings → Lights**, select a light to tune it or choose **Add a light**
to find a device or enter it manually. Changes take effect on **Save changes**.
Removing the last device switches sync off. If another screen saves first,
the display keeps your draft and offers to reload the saved list. Note any
edits you want to reapply before choosing **Discard & reload**.

The kiosk requests WLED discovery only while idle. Its single-flight scanner is
dormant without recent setup demand, caps each LAN batch at 512 total probes and
retains a short TTL cache. Configuration accepts at most 16 devices and 2,048
pixels per device. The renderer distinguishes active, genuine idle and temporary
backend failure; brief failures retain the last frame, while real idle releases
WLED realtime mode.

```json
"wled": {
  "enabled": true,
  "devices": [
    {
      "host": "192.168.1.67",
      "name": "Record halo",
      "pixel_count": 120,
      "reverse": false,
      "phase_offset": 0.0,
      "brightness": 0.8,
      "gamma": 1.0
    }
  ],
  "palette_colors": 3,
  "saturation_boost": 1.3,
  "gradient_drift_seconds": 1.8,
  "dim_band_width": 3,
  "play_fps": 30,
  "pause_fps": 1,
  "pause_release_seconds": 60,
  "realtime_timeout_seconds": 2
}
```

Per-device bounds are `phase_offset` -1..1 turns, `brightness` 0.05..1 and
`gamma` 0.5..3. The service builds one frame per unique rendering shape, not
once per identical strip. Runtime health is published atomically as schema v1
at `/run/spotify-display/wled-status.json`.

One WLED device can follow a Philips Hue light instead of the record's colours.
Home Assistant sends that light's colour to the display over UDP port 21336; the
display needs no bridge or Home Assistant credentials. Set these on
`spotify-wled.service` with a systemd drop-in:

| Setting | Meaning |
|---|---|
| `WLED_HUE_DEVICE` | Host of the WLED device, as written in `config.json` |
| `WLED_HUE_SOURCE` | IPv4 address of the sender; anything else is ignored |
| `WLED_HUE_LIGHT` | Hue light number |
| `WLED_HUE_ALWAYS` | `1` keeps following while paused or idle |

The device returns to the record's colours 16 seconds after the feed stops.

## GPIO

`rpi-lgpio` provides Pi 5-compatible RPi.GPIO semantics. Buttons are wired from
BCM pin to ground with internal pull-ups:

| BCM | Action |
|---:|---|
| 17 | Previous |
| 27 | Play/pause |
| 22 | Next |
| 23 | Volume down |
| 24 | Volume up |

All actions go through the local receiver API; no hard-coded ALSA `Master`
control is used.

## Development and verification

```bash
# after setup, or in an environment containing both lock files:
venv/bin/python -m pytest -q
venv/bin/python scripts/check_inline_js.py templates/index.html templates/join.html templates/connect.html
./scripts/validate.sh
```

On a development machine with Python Playwright and Chromium installed, run
the optional touch and phone checks. Both use disposable test data.

```bash
python3 scripts/check_display_ui.py --screenshots /tmp/display-preview
python3 -m pytest -q tests/owner_browser.py
```

For manual browser checks without a Spotify account or receiver:

```bash
MOCK_DISPLAY_PORT=5105 python3 scripts/run_mock_display.py
# open http://127.0.0.1:5105/?diag=1 at a 1080 x 1080 viewport
curl -X POST http://127.0.0.1:5105/__mock/state/next
curl -X POST http://127.0.0.1:5105/__mock/state/idle
```

Fixture states are `playing`, `paused`, `next`, `noart`, `badart`, `idle` and
`error`.
This harness is development-only and deliberately uses Flask's loopback
development server; production continues to use Waitress via `serve.sh`.

CI runs the hash-locked runtime plus `requirements-test.lock` on Python 3.11
and 3.13. Update `requirements.lock` with pip-tools only when intentionally
changing `requirements.txt`; update the small test lock when changing pytest,
and review every transitive/hash change.

The remaining target-only acceptance checks are recorded in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): systemd parsing, actual HID/GPIO/WLED,
network recovery, 1080 x 1080 frame timing, thermals and throttling.

## Further documentation

- [Audit remediation and residual work](docs/REMEDIATION.md)
- [Security and trust model](docs/SECURITY.md)
- [Deployment and rollback](docs/DEPLOYMENT.md)
- [Troubleshooting](TROUBLESHOOTING.md)
- [Case design](CASE_DESIGN.md)
- [Changelog](CHANGELOG.md)
