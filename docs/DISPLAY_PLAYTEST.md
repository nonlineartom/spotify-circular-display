# Round display play-test

Use the [deployment and rollback guide](DEPLOYMENT.md) for the candidate release.
Keep the current working version and back up the live configuration and shared
catalogue before the change. Check the Pi's local edits and audio output first.
The web server, templates, static files and Python modules belong to the same
release. Restart the display service and Chromium kiosk together. Verify the
service units on the Pi.

## First pass on the glass

Start with a quiet volume and a familiar album. Judge the layout at the usual
listening distance and try it with both hands.

| Try | Pass condition |
| --- | --- |
| Wake a dimmed display. Play a song and leave it alone for eight seconds. | The record stays centred at full size. The arrows, times, menu and next lyric hide. The current lyric and track details sit near the rim. |
| Tap where Tracks was hidden. Repeat at the right edge after another eight seconds. | Each first tap only reveals the controls. A second tap opens Tracks or skips once. |
| On the idle shelf touch a gap, drag vertically, then tap near the edge of the centre sleeve. | Only the last action starts music. The sleeve stays visible until the receiver responds. |
| Open Tracks, Library and Controls in turn. Use Back, Close and the dock. | Each visible action responds. Back preserves the last position. Close reaches the player. No control falls under the bezel. |
| Browse Shelf, Grid and Mosaic. Search for a saved weekly playlist from Vinyl. | The centre title is clear. The layout sticks. Search finds the playlist across collections. No accidental play while scrolling. |
| Inspect the longest title and pressing note. Flick through a long album during a track change. | The notes scroll separately. Play and Add to queue remain reachable. The list stays where you left it. |
| Tap the far end of the volume bar, drag a little, then try the step buttons. Repeat for brightness if fitted. | A lone tap does nothing. A drag adjusts smoothly. Volume steps by five points. Brightness steps by ten logical points within the hardware limit. |
| Try a slow swipe, a fast swipe, a steep diagonal and the two-finger controls. | Deliberate horizontal skips fire once. Feedback matches the outcome. Multi-touch never activates a button underneath. |
| Compare a pale sleeve, a dark sleeve and a bold pattern at full spin. Reveal the menu. | The artwork shows through the captions and controls. The words stay readable as the sleeve turns. The title and menu share a continuous tint. |
| Pause and resume. Try light artwork, missing artwork and a track with long synced lyrics. | The text stays legible and the active line fits. The record starts, stops and changes sleeve smoothly. |
| Try a 45 RPM single. Tap the spindle with the controls hidden, then tap it again. Adjust volume with two fingers. | Each tap toggles playback once. The label clears both captions and the fader stays clear of the skip icon. |
| Seek backwards across several lyrics. Follow with a track without synced lyrics. | The current line follows the seek. Long lines take priority over the next cue. The top of the artwork is clear when there are no lyrics. |

## Settings and handoff

- Open **Controls → gear**. Verify Back returns to Controls. Check the phone
  and kiosk both show the expected lights. Stage a small change and use Discard.
  Test saving on a spare light and restore the original value. Check Hue status
  where configured.
- Confirm People lists the expected names. On a household library, Guest access
  should give instructions. Cancel any Disconnect prompt. If testing sign-in,
  use a consenting guest account and check QR readability, expiry and success.
  Switch listeners and check the previous library disappears.
- Exercise Vinyl removal and Undo with a disposable test record only. Verify the
  catalogue order and metadata afterwards. Keep the catalogue backup until done.
- Check Device status while audio is playing. Leave the kiosk alone for five
  minutes on a clean utility screen, then repeat with an unsaved lighting draft.
  The draft must survive. Check idle dimming and return to playback.

## Release decision

Use `?diag=1` to compare frame times and memory against the current build during
playback, browsing and repeated menu switches. Check audio continuity, lighting
and service logs. Keep the existing release if any unintended playback, volume
jump, lost draft, cross-listener data, persistent blank screen or new audio
dropout occurs. Record the screen, starting state, action and outcome for each
issue.
