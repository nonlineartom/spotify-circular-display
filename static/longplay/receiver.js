'use strict';
// Playback is observed from Connect. A write never advances to an invented track.
let reading = null,
  readAgain = false,
  readAt = -Infinity,
  signalOpen = false,
  command = null,
  disconnectedAt = 0;
let lastActivity = performance.now(),
  lastProgress = 0,
  progressAt = 0,
  motionAt = 0,
  reportedPlaying = false;
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function api(path, payload = null, limit = 6000) {
  const resp = await fetch(path, {
    ...(payload === null
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        }),
    cache: 'no-store',
    signal: AbortSignal.timeout(limit),
    redirect: 'error',
    credentials: 'same-origin',
  });
  const data = resp.status === 204 ? {} : await resp.json();
  return {
    data,
    ok: resp.ok,
    status: resp.status,
    gridRevision: Number(resp.headers.get('X-Vinyl-Grid')) || 0,
    epoch: data.profile_epoch || resp.headers.get('X-Spotify-Profile-Epoch'),
    state: data.profile_state || resp.headers.get('X-Spotify-Profile-State'),
  };
}
function validScope(reply, generation) {
  if (generation !== scopeSerial) return false;
  if (reply.data.code === 'profile_changed' || (reply.epoch && reply.epoch !== s.epoch)) {
    poll();
    return false;
  }
  return true;
}
function forgetListener() {
  forgetLibrary();
  command = null;
  locking = false;
  releaseTouches();
  lastProgress = 0;
  motionAt = 0;
  reportedPlaying = false;
  const { motion, finish, brightness, lightOK } = s;
  s = { ...startState(), motion, finish, brightness, lightOK };
  historyStack = [];
  angleReset = true;
  say('');
}
function readScope(reply) {
  const reset = s.epoch && (reply.epoch !== s.epoch || reply.state !== s.profile);
  if (reset) forgetListener();
  s.epoch = reply.epoch;
  s.profile = reply.state;
  return reset;
}
function incoming(data) {
  const item = data.item,
    album = item.album || {},
    uri = stringOf(item.uri);
  const aUri =
    typeof album.id === 'string' && identity('spotify:album:' + album.id)
      ? 'spotify:album:' + album.id
      : '';
  const id = identity(aUri);
  const year = stringOf(album.release_date).slice(0, 4);
  const artist = (item.artists || [])
    .map((a) => stringOf(a.name))
    .filter(Boolean)
    .join(', ');
  const image = picture(album.images?.[0]?.url);
  const info = {
    title: stringOf(album.name),
    image,
    year: /^\d{4}$/.test(year) ? year : '',
    label: stringOf(album.label),
    release: stringOf(album.release_date),
    format: album.album_type === 'single' ? 'Single' : 'Album',
  };
  if (id && !find(id)) records.set(id, { ...baseRecord({ uri: aUri, subtitle: artist }), ...info });
  if (id && find(id) && !find(id).library) Object.assign(find(id), info, { artist });
  return {
    title: stringOf(item.name) || 'Untitled',
    uri,
    id,
    album: info,
    artist,
    index: -1,
    length: Math.max(0, Number(item.duration_ms) || 0) / 1000,
  };
}
function stale() {
  const was = s.offline;
  if (!disconnectedAt) disconnectedAt = performance.now();
  s.offline = true;
  s.play = false;
  s.buffering = false;
  s.volume = null;
  if (!was) {
    clearGridWarmup();
    if (['listen', 'deck', 'welcome', 'device', 'room', 'standby'].includes(s.view)) repaint();
    else {
      motor();
      say('Receiver offline · Reconnecting');
    }
  }
  if (performance.now() - disconnectedAt > 8500 && s.epoch) {
    forgetListener();
    s.offline = true;
    home('welcome');
  }
}
function receive(reply) {
  if (!reply.epoch) {
    stale();
    return;
  }
  const reset = readScope(reply);
  if (!reply.ok) {
    if (reset) home('welcome');
    stale();
    return;
  }
  const time = performance.now(),
    d = reply.data,
    old = s.song,
    wasPlaying = s.play,
    wasOffline = s.offline,
    wasBuffer = s.buffering;
  disconnectedAt = 0;
  s.offline = false;
  if (reply.status === 204) {
    reportedPlaying = false;
    s.song = null;
    s.pos = 0;
    s.volume = null;
    s.play = false;
    s.buffering = false;
    if (reset || ['deck', 'listen', 'metadata'].includes(s.view)) home('welcome');
    else if (old || wasOffline) repaint();
  } else if (d.item) {
    const next = incoming(d);
    const change = old?.uri !== next.uri || old?.title !== next.title;
    const enriched =
      old?.id !== next.id ||
      old?.album.image !== next.album.image ||
      old?.album.format !== next.album.format ||
      old?.album.title !== next.album.title ||
      old?.artist !== next.artist;
    const ms = clamp(Number(d.progress_ms) || 0, 0, next.length * 1000);
    const running = !!d.is_playing && !d.is_buffering;
    if (change || ms !== lastProgress || (!reportedPlaying && running)) {
      lastProgress = ms;
      motionAt = time;
    }
    reportedPlaying = running;
    s.song = next;
    matchTrack();
    s.buffering = !!d.is_buffering;
    s.play = !!d.is_playing && !s.buffering;
    if (s.play && time - motionAt > 14500) {
      s.play = false;
      s.buffering = true;
    }
    if (!held && !seeking) {
      s.pos = ms / 1000;
      progressAt = time;
    }
    const vol = d.device?.volume_percent;
    if (!levelJobs.volume && touch?.k !== 'volume')
      s.volume = Number.isFinite(vol) ? clamp(vol, 0, 100) : null;
    if (s.play) lastSound = time;
    if (old?.id !== next.id) angleReset = true;
    if (change) {
      for (const [id, r] of records) {
        if (r.relatedToken !== next.uri) delete r.relatedToken;
        if (!r.library && !r.relatedToken && id !== s.record && id !== s.song.id && !details.has(id))
          records.delete(id);
      }
    }
    if (reset || s.view === 'welcome' || (s.view === 'standby' && s.play && (!wasPlaying || !old)))
      home('listen');
    else if (change || enriched || wasOffline || s.play !== wasPlaying || s.buffering !== wasBuffer)
      playbackChanged();
    else if (!held && (s.view === 'listen' || s.view === 'deck')) now();
  } else {
    stale();
    return;
  }
  // A refresh started from a phone can finish while this grid is already open.
  if (lastCrate && reply.gridRevision > gridRevision && !crateTask) refreshLibrary();
  if (s.view === 'room') paintLevels();
  if (reset) say('Listener changed · Draft cleared');
  if (!lastCrate && !crateTask && ['shelf', 'search', 'playlists', 'device', 'groups'].includes(s.view))
    checkLibrary();
}
function poll() {
  if (reading) {
    readAgain = true;
    return reading;
  }
  reading = (async () => {
    try {
      const reply = await api('/api/now-playing', null, 4800);
      receive(reply);
    } catch (error) {
      if (!(error instanceof TypeError || error.name === 'TimeoutError'))
        console.warn('Could not read playback', error.name);
      stale();
    } finally {
      readAt = performance.now();
      reading = null;
      if (readAgain) {
        readAgain = false;
        void poll();
      }
    }
  })();
  return reading;
}
function listenForChanges() {
  if (window.EventSource) {
    const events = new EventSource('/api/events');
    events.onopen = () => {
      signalOpen = true;
    };
    events.onerror = () => {
      signalOpen = false;
    };
    events.addEventListener('playback', () => poll());
    window.addEventListener('pagehide', () => events.close(), { once: true });
  }
  setInterval(() => {
    const t = performance.now();
    const every =
      !signalOpen || s.offline || s.buffering || s.view === 'room' || (s.song && !s.song.id)
        ? 2000
        : s.play
          ? 10500
          : 18000;
    if (!reading && t - readAt >= every) poll();
    if (s.view === 'standby') refreshClock();
    if (s.play && s.song && !held && !seeking && !s.offline) {
      s.pos = Math.min(s.song.length, s.pos + (t - progressAt) / 1000);
      progressAt = t;
      if (s.view === 'listen' || s.view === 'deck') now();
      if (t - motionAt > 14500 && !reading && t - readAt > 1700) poll();
    }
    if (s.play) lastSound = t;
    if (!touch && !locking && !command && !document.hidden) {
      if (s.view !== 'standby' && !s.play && t - Math.max(lastActivity, lastSound) > 300000)
        home('standby');
      else if (!['listen', 'welcome', 'standby'].includes(s.view) && t - lastActivity > 180000)
        home(s.song ? 'listen' : 'welcome');
    }
  }, 1000);
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) location.reload();
  });
}
const readyForWrite = () => s.epoch && !s.offline && !command && !locking;
async function dispatch(path, body, observed, showPlayer = false) {
  if (!readyForWrite())
    return say(s.offline ? 'Waiting for the receiver' : 'Waiting for confirmation…');
  const token = (command = {}),
    generation = scopeSerial;
  const origin = s.view;
  const previous = historyStack.length;
  panel.classList.add('pending');
  say('Waiting for the player…');
  try {
    const reply = await api(path, body, 12500);
    if (!validScope(reply, generation)) return;
    if (!reply.ok) {
      say(
        reply.status === 409
          ? 'Selection changed · Check Spotify'
          : 'Couldn’t start that action. Check Spotify.'
      );
      poll();
      return;
    }
    for (const delay of [100, 420, 920, 1500, 1950]) {
      await wait(delay);
      if (token !== command) return;
      await poll();
      if (token !== command) return;
      if (observed()) {
        if (showPlayer && origin === s.view && previous === historyStack.length) home('listen');
        say('');
        return;
      }
    }
    say('No confirmation yet · Check Spotify');
  } catch {
    if (generation === scopeSerial) say('No reply · Check Spotify before trying again');
    poll();
  } finally {
    if (token === command) command = null;
    if (!command) panel.classList.remove('pending');
    arm();
  }
}
function transport(key) {
  if (!s.song || !readyForWrite()) return;
  const before = s.song.uri,
    playing = s.play,
    pos = s.pos;
  const name = { toggle: 'play-pause', prev: 'previous', next: 'next' }[key];
  return dispatch(
    '/api/control/' + name,
    {},
    () =>
      s.song &&
      !s.buffering &&
      (key === 'toggle' ? s.play !== playing : s.song.uri !== before || (pos > 2 && s.pos < 2))
  );
}
async function playRecord(id, index = null) {
  const r = find(id);
  if (!r || !r.playable) return say('This record isn’t available');
  if (!readyForWrite()) return say('Waiting for the player');
  const selection = index == null ? '' : r.tracks[index]?.[2];
  if (index != null && !selection) return say('No track selected');
  let path, body;
  if (r.library) {
    path = '/api/library/play';
    body = { uri: r.uri, profile_epoch: s.epoch, ...(selection ? { track_uri: selection } : {}) };
  } else if (r.id === s.song?.id) {
    if (!selection && !r.tracks.length) return say('Waiting for the track list');
    path = '/api/album/play-track';
    body = { uri: selection || r.tracks[0][2] };
  } else if (r.relatedToken && r.relatedToken === s.song?.uri) {
    path = '/api/artist/play';
    body = { uri: r.uri, skip_to_uri: selection || null };
  } else return say('This record is no longer on the shelf');
  const before = s.song?.uri;
  await dispatch(
    path,
    body,
    () =>
      s.play &&
      s.song &&
      (selection ? s.song.uri === selection : r.program ? s.song.uri !== before : s.song.id === id),
    true
  );
}
let seeking = false;
async function seekTo(seconds) {
  if (seeking || !s.song || !readyForWrite()) return;
  seeking = true;
  const key = s.song.uri;
  try {
    const reply = await api('/api/control/seek', { position_ms: Math.round(seconds * 1000) });
    if (s.song?.uri === key && (!reply.ok || reply.status === 202)) say('Seek not confirmed');
  } catch {
    say('Could not confirm the position');
  } finally {
    seeking = false;
    poll();
  }
}
// No speculative state, automatic retries, or concurrent appends.
async function queueFirst() {
  const r = find(s.stack[0]);
  if (!r?.library || s.blocked.includes(r.id) || !readyForWrite())
    return say('Check playback before sending');
  const epoch = s.epoch,
    revision = scopeSerial;
  locking = true;
  const btn = $('[data-do="confirm"]');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Sending…';
  }
  const confirmation = Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, '0')
  ).join('');
  try {
    const reply = await api(
      '/api/library/queue',
      { uri: r.uri, profile_epoch: epoch, confirmation },
      35000
    );
    if (!validScope(reply, revision)) return;
    if (
      reply.ok &&
      reply.data.status === 'ok' &&
      reply.data.queued > 0 &&
      reply.data.queued === reply.data.of
    ) {
      s.problem = 'Added ' + reply.data.queued + ' tracks';
      s.stack.shift();
    } else if (reply.data.queued === 0 && reply.status !== 202 && reply.status === 503) {
      s.problem = 'Nothing added. Check the player.';
    } else {
      s.blocked.push(r.id);
      s.problem =
        (Number.isInteger(reply.data.queued) ? reply.data.queued + ' confirmed. ' : '') +
        'Check the queue in Spotify.';
    }
  } catch {
    if (revision === scopeSerial) {
      s.blocked.push(r.id);
      s.problem = 'No reply. Check the queue in Spotify.';
    }
  } finally {
    if (revision === scopeSerial) {
      locking = false;
      if (s.view === 'send') {
        historyStack.pop();
        s.view = 'stack';
        render();
      }
    }
  }
}

let lastSound = -Infinity;
const levelJobs = { volume: null, brightness: null };
let dimJob = false,
  screenMode = '',
  desiredMode = '',
  lightPoll = 0;
function paintLevels() {
  for (const name of ['volume', 'brightness']) {
    const bar = $('[data-level="' + name + '"]');
    if (!bar) continue;
    const value = s[name],
      enabled = Number.isFinite(value) && (name === 'volume' ? !s.offline && s.song : s.lightOK);
    $('[id="' + name + '-value"]').textContent = enabled ? value + '%' : '—';
    bar.setAttribute('aria-disabled', String(!enabled));
    bar.setAttribute('aria-valuenow', String(enabled ? value : 0));
    $$('.' + name + ' .round').forEach((b) => (b.disabled = !enabled));
    $$('b', bar).forEach((el, i) =>
      el.classList.toggle('filled', enabled && i * (name === 'volume' ? 5 : 10) < value)
    );
  }
}
async function readLight() {
  const when = ++lightPoll;
  try {
    const reply = await api('/api/backlight');
    if (!reply.ok || when !== lightPoll || dimJob || levelJobs.brightness || touch?.k === 'brightness')
      return;
    screenMode = reply.data.mode;
    s.lightOK = reply.data.enabled && reply.data.available;
    s.brightness = Number.isFinite(reply.data.active_percent) ? reply.data.active_percent : null;
    paintLevels();
    syncLight();
  } catch {
    /* The receiver does not depend on HID. */
  }
}
async function syncLight() {
  desiredMode = s.view === 'standby' ? 'idle' : 'active';
  if (!s.lightOK || !screenMode || screenMode === desiredMode || dimJob || levelJobs.brightness) return;
  const mode = desiredMode;
  dimJob = true;
  try {
    const reply = await api('/api/backlight', { mode });
    if (reply.ok) screenMode = reply.data.mode;
  } catch {
    /* A failed mode change is retried on the next read. */
  } finally {
    dimJob = false;
    if (desiredMode !== mode) syncLight();
  }
}
function updateLevel(name, value, commit = false, exactStep = false) {
  if (
    !Number.isFinite(s[name]) ||
    !Number.isFinite(value) ||
    (name === 'volume' ? s.offline || !s.song : !s.lightOK)
  )
    return;
  const step = name === 'volume' ? 5 : 10;
  s[name] = clamp(
    exactStep && name === 'volume' ? Math.round(value) : Math.round(value / step) * step,
    name === 'volume' ? 0 : 10,
    100
  );
  paintLevels();
  if (!commit) return;
  const job = levelJobs[name];
  if (job && job.scope === scopeSerial) {
    job.next = s[name];
    return;
  }
  const ticket = (levelJobs[name] = { scope: scopeSerial, next: s[name] });
  (async () => {
    try {
      while (ticket.next !== null && ticket.scope === scopeSerial) {
        const percent = ticket.next;
        ticket.next = null;
        const r = await api(name === 'volume' ? '/api/control/volume' : '/api/backlight', { percent });
        if (!r.ok || r.status === 202) throw Error();
      }
    } catch {
      if (ticket.scope === scopeSerial) say('Level not confirmed · Check the device');
    } finally {
      if (levelJobs[name] === ticket) levelJobs[name] = null;
      if (name === 'volume') poll();
      else {
        readLight();
        syncLight();
      }
    }
  })();
}
