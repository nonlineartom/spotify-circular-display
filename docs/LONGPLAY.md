# Longplay for the circular panel

This is the working version of the Longplay study for the 1080 × 1080 touchscreen. It shares the existing receiver, authorisation, lighting, backlight and radio services. The offline studio gallery stays separate. No demonstration records, fake timings or fake controls are used here.

## Using the panel

- Wake the clock, then tap **Records** or **Menu**. Playlists are in Collections, and also on the idle menu. Search matches the records and playlists currently loaded for this listener.
- Tap a playing record to reveal transport. Swipe horizontally for previous or next. Swipe up for the shelf. Hold to see the cue dial when track spacing allows, or choose a track from the list. Dragging the dial only selects. The play button commits.
- Tap a sleeve to inspect it. **Play record** starts from track one. A track starts in album context. **Stack** holds a draft of up to four different albums in this tab. **Queue first record → Send record** appends a single album in order. This is Spotify's queue. There is no transaction or undo. If the result is uncertain, inspect the queue in Spotify before adding anything else. A short in-memory receipt blocks duplicate submissions of the same confirmation. Refresh, listener handoff or leaving the player for a full-page tool clears the draft.
- **Time finder** fits one record or a double bill into 15–90 minutes. It uses verified running times and offers up to three close fits from the records checked so far. It checks up to six further records per tap. Durations are music time. Device transitions and crossfade can change actual elapsed time.
- For a physical album open **Record → ⓘ → Edit pressing**. Store a shared shelf location, note and first track on side B. The phone route is **Settings → Device → Vinyl shelf & side marks**. A side marker never pauses playback by itself. Only a complete, unchanged running order gets a split. Clear the two text fields and choose no break to remove a note. Notes are visible to authorised household users, including on the panel.
- **Menu → Room** controls sound, display brightness, people, lights and the optional radio. **Display** cycles vinyl finish and speed. The house illustration spins on the welcome screen. Spotify sleeves stay whole, legible and upright over the turning vinyl. Tap Spotify for the corresponding phone link. Classic keeps the legacy gestures, lyrics and visualisations.

## Browsing by page

Open **Records → Grid** and swipe in either direction. Longplay prepares up to one page of covers following the last turn, including the wrap between the first and last pages. On entering the grid it looks forwards. It gives visible covers priority and drops the previous candidates on a reversal, exit or listener change. A fresh visit starts forwards.

The grid prefers the smaller square image supplied by Spotify. An album on Vinyl or Recently spun may use its existing original Spotify cover when there is no smaller one. The player and single-sleeve view always retain the full-size image. Preparing covers does not issue metadata requests or alter the queue. A hidden tab, offline state, Data Saver or a reported 2G connection disables this extra work.

## Interface selection

With no saved preference the panel boots Classic. **Settings → Device → Use Longplay player** enables it. **Menu → Room → Device → Classic player → Use Classic** switches back. Neither changes the listening account. If a script fails at boot there is a nine-second fallback. From the Pi itself, `/?classic=1` opens the old UI and `/?longplay=1` previews the new one. Proxied requests cannot opt in. The player choice and speed live in `longplay-panel.json` and the shelf notes in `longplay-pressings.json`, alongside the configured vinyl library. These files are independent of the catalogue and credentials. A previous software version ignores them.

## Verification

Run `bash scripts/validate.sh`. For optional end-to-end checks with Playwright and a local browser run `python3 scripts/check_longplay_ui.py` (add `--channel chrome` for installed Chrome). It uses a temporary server, local art and a simulated receiver. There is no live Spotify connection. The classic check remains `python3 scripts/check_display_ui.py` and settings tests are `python3 -m pytest -q tests/owner_browser.py`.

All assets are local. The wave is original art from the Longplay study. Archivo, DM Sans and IBM Plex Mono have their OFL files alongside them. The black and white Spotify wordmarks are from the [official design kit](https://developer.spotify.com/documentation/design) and belong to Spotify. They are used for attribution. No Spotify catalogue images or music are included in the release.
