'use strict';
// Keep the full text index, only a few sleeves and up to 24 complete lists.
// All identifiers going into markup come from this deliberately narrow grammar.
const ids = /^spotify:(album|playlist|track|episode):([A-Za-z0-9_-]{1,128})$/;
const identity = (uri) => {
  const m = ids.exec(uri);
  return m ? m[1][0] + '-' + m[2] : '';
};
const collectionKeys = [
  'vinyls',
  'saved',
  'rotation',
  'recent',
  'deeper',
  'house',
  'made_for_you',
  'yours',
];
const baseNames = {
  all: 'All records',
  vinyls: 'Vinyl',
  saved: 'Saved albums',
  rotation: 'In rotation',
  recent: 'Recently spun',
  deeper: 'Deeper cuts',
  house: 'House picks',
  made_for_you: 'Made for you',
  yours: 'Your playlists',
};
const groups = { ...baseNames };
let records = new Map(),
  catalogue = [],
  playlists = [],
  loadState = '',
  details = new Map(),
  crateTask = null,
  crateTimer,
  lastCrate = 0,
  gridRevision = 0,
  crateRetry = 0,
  lengthJob = null,
  scopeSerial = 0,
  seenLengths = new Set();
const stringOf = (v) => (typeof v === 'string' ? v.slice(0, 512) : '');
function picture(src) {
  if (typeof src !== 'string' || src.length > 2048) return '';
  if (/^\/static\/[a-zA-Z0-9_.\/-]+$/.test(src) && !src.includes('..')) return src;
  try {
    const u = new URL(src);
    if (
      u.protocol === 'https:' &&
      !u.username &&
      !u.password &&
      !u.port &&
      /(^|\.)(scdn\.co|spotifycdn\.com|spotify\.com)$/.test(u.hostname)
    )
      return u.href;
  } catch {}
  return '';
}
function baseRecord(item = {}) {
  const uri = stringOf(item.uri);
  return {
    uri,
    id: identity(uri),
    program: uri.startsWith('spotify:playlist:'),
    groups: [],
    tracks: [],
    marks: [],
    title: stringOf(item.title) || 'Untitled',
    artist: stringOf(item.subtitle),
    image: picture(item.image),
    gridImage: picture(item.grid_image),
    tint: /^#[\da-f]{6}$/i.test(item.accent) ? item.accent : '#d67242',
    playable: item.playable !== false,
    format: 'Album',
    year: '',
    label: '',
    duration: 0,
    complete: false,
    library: false,
  };
}
const placeholder = baseRecord();
function nowRecord() {
  if (!s.song) return placeholder;
  return { ...(find(s.song.id) || placeholder), ...s.song.album, artist: s.song.artist };
}
// At most one extra page. A handoff, a hidden window or rapid navigation
// drops speculative work. Never block a visible image on the warm list.
let warmedGrid = [],
  gridGeneration = 0,
  warmTimer,
  pageDirection = 1;
// No extra metadata requests. Only an existing canonical sleeve URL from
// Vinyl or Recently spun may substitute for a missing grid variant.
function warmableCover(record) {
  if (record.gridImage) return record.gridImage;
  if (!record.groups.some((name) => name === 'vinyls' || name === 'recent')) return '';
  return /^https:\/\/i\.scdn\.co\/image\/[A-Za-z0-9]{1,192}$/.test(record.image)
    ? record.image
    : '';
}
function clearGridWarmup() {
  gridGeneration++;
  clearTimeout(warmTimer);
  // Drop pending offscreen references too. Visible nodes own their own requests.
  for (const image of warmedGrid) image.removeAttribute('src');
  warmedGrid.length = 0;
}
function mayPrepareGrid() {
  const network = navigator.connection;
  return (
    s.view === 'grid' &&
    !s.offline &&
    !document.hidden &&
    navigator.onLine !== false &&
    !network?.saveData &&
    !['slow-2g', '2g'].includes(network?.effectiveType)
  );
}
function prepareNextGrid() {
  clearGridWarmup();
  if (s.view !== 'grid') pageDirection = 1;
  if (!mayPrepareGrid()) return;
  const list = rack(),
    count = Math.ceil(list.length / 6);
  if (count < 2) return;
  const from = mod(s.page + pageDirection, count) * 6;
  const images = [...new Set(list.slice(from, from + 6).map(warmableCover).filter(Boolean))];
  if (!images.length) return;
  const token = gridGeneration;
  warmTimer = setTimeout(async () => {
    await Promise.allSettled($$('.matrix img', panel).map(node => node.decode()));
    if (gridGeneration !== token || !mayPrepareGrid()) return;
    warmedGrid = images.map((src) => {
      const image = new Image();
      image.referrerPolicy = 'no-referrer';
      image.decoding = 'async';
      image.fetchPriority = 'low';
      image.src = src;
      image.decode().catch(() => {});
      return image;
    });
  }, 80);
}

function forgetLibrary() {
  pageDirection = 1;
  clearGridWarmup();
  clearTimeout(crateTimer);
  scopeSerial++;
  crateTask = null;
  lengthJob = null;
  loadState = '';
  lastCrate = 0;
  gridRevision = 0;
  crateRetry = 0;
  details.clear();
  records.clear();
  catalogue = [];
  playlists = [];
  seenLengths.clear();
}
function adoptLibrary(data) {
  const next = new Map();
  const focus = focusRecord()?.id;
  const old = records;
  for (const sec of data.sections || []) {
    if (!collectionKeys.includes(sec.id) || !Array.isArray(sec.items)) continue;
    for (const item of sec.items) {
      if (!item || typeof item.uri !== 'string' || !/^spotify:(album|playlist):/.test(item.uri))
        continue;
      const key = identity(item.uri);
      if (!key) continue;
      if (!next.has(key)) {
        const existing = old.get(key),
          fresh = baseRecord(item);
        if (existing && !existing.library) existing.lastRead = 0;
        if (existing)
          Object.assign(existing, {
            title: fresh.title,
            artist: fresh.artist,
            image: fresh.image || existing.image,
            gridImage: fresh.gridImage,
            tint: fresh.tint,
            playable: fresh.playable,
            groups: [],
            library: true,
          });
        fresh.library = true;
        next.set(key, existing || fresh);
      }
      const r = next.get(key);
      if (!r.gridImage) r.gridImage = picture(item.grid_image);
      if (!r.groups.includes(sec.id)) r.groups.push(sec.id);
    }
  }
  for (const r of next.values())
    if (!r.groups.includes('vinyls')) {
      r.marks = [];
      r.pressing = null;
    }
  for (const [id, r] of old) {
    if (!next.has(id) && (s.song?.id === id || r.relatedToken === s.song?.uri)) {
      r.library = false;
      r.groups = [];
      r.marks = [];
      r.pressing = null;
      next.set(id, r);
    }
  }
  records = next;
  catalogue = Array.from(next.values()).filter((r) => !r.program && r.library);
  playlists = Array.from(next.values()).filter((r) => r.program && r.library);
  s.stack = s.stack.filter((id) => find(id)?.library);
  if (!rack().length) s.group = 'all';
  s.index = Math.max(
    0,
    rack().findIndex((r) => r.id === focus)
  );
  s.page = Math.min(s.page, Math.max(0, Math.ceil(rack().length / 6) - 1));
  if (s.song) matchTrack();
  lastCrate = Date.now();
  loadState = data.building
    ? 'Updating'
    : data.failed_sources?.length
      ? 'Some sections unavailable'
      : '';
}
function refreshLibrary(manual = false) {
  if (!s.epoch || crateTask) return crateTask;
  clearTimeout(crateTimer);
  const generation = scopeSerial,
    epoch = s.epoch;
  loadState = manual ? 'Refreshing' : 'Loading';
  if (manual) say('Refreshing the library…');
  crateTask = (async () => {
    try {
      if (manual) {
        const res = await api('/api/crate/refresh', { profile_epoch: epoch });
        if (!validScope(res, generation)) return;
        if (!res.ok) throw Error();
      }
      const reply = await api('/api/crate', null, 16500);
      if (!validScope(reply, generation)) return;
      if (!reply.ok || !Array.isArray(reply.data.sections)) throw Error();
      if (!reply.data.building || reply.data.sections.length) {
        adoptLibrary(reply.data);
        gridRevision = reply.gridRevision;
      }
      else loadState = 'Updating';
      if (reply.data.building && ++crateRetry <= 5)
        crateTimer = setTimeout(() => refreshLibrary(), 3000 * crateRetry);
      else crateRetry = 0;
    } catch {
      if (generation !== scopeSerial) return;
      loadState = 'Library unavailable';
    } finally {
      if (generation === scopeSerial) {
        crateTask = null;
        if (
          [
            'groups',
            'shelf',
            'grid',
            'search',
            'results',
            'playlists',
            'fit',
            'stack',
            'album',
            'send',
            'device',
          ].includes(s.view)
        )
          repaint();
        if (manual) say(loadState || 'Library refreshed');
      }
    }
  })();
  return crateTask;
}
function checkLibrary() {
  if (!lastCrate || Date.now() - lastCrate > 300000) refreshLibrary();
}
function setDetails(r, payload) {
  const meta = payload.album_metadata || {},
    rows = Array.isArray(payload.tracks) ? payload.tracks.slice(0, 500) : [];
  const tracks = rows
    .filter((t) => t && typeof t.uri === 'string' && identity(t.uri).startsWith('t-'))
    .map((t) => [
      stringOf(t.name) || 'Untitled track',
      Number.isInteger(t.duration_ms) && t.duration_ms > 0 ? t.duration_ms / 1000 : 0,
      t.uri,
    ]);
  const valid = tracks.length > 0 && tracks.length === rows.length && tracks.every((t) => t[1] > 0);
  r.complete = valid && (meta.total_tracks === tracks.length || (!r.library && !meta.total_tracks));
  r.tracks = tracks;
  r.release = stringOf(meta.release_date) || r.release;
  r.year = /^\d{4}/.test(r.release) ? r.release.slice(0, 4) : '';
  r.label = stringOf(meta.label) || r.label;
  if (meta.album_type)
    r.format =
      meta.album_type === 'single'
        ? 'Single'
        : meta.album_type === 'compilation'
          ? 'Collection'
          : 'Album';
  const ms = rows.reduce((sum, t) => sum + (Number.isInteger(t?.duration_ms) ? t.duration_ms : 0), 0);
  if (r.complete && meta.total_tracks === tracks.length && meta.duration_ms === ms)
    r.duration = ms / 1000;
  else if (!r.library && r.complete) r.duration = ms / 1000;
  else r.duration = 0;
  r.pressing = payload.pressing;
  const b = r.pressing?.side_b;
  r.marks =
    Number.isInteger(b) && b > 0 && b < tracks.length
      ? [
          { letter: 'A', from: 0, to: b },
          { letter: 'B', from: b, to: tracks.length },
        ]
      : [];
  r.lastRead = Date.now();
  r.failure = tracks.length ? '' : 'Track list unavailable';
  if (s.song?.id === r.id) matchTrack();
  details.delete(r.id);
  details.set(r.id, r);
  if (details.size > 24) {
    for (const [key, old] of details) {
      if (key === s.song?.id || key === s.record || s.stack.includes(key)) continue;
      details.delete(key);
      old.tracks = [];
      old.marks = [];
      old.complete = false;
      old.lastRead = 0;
      if (!old.library && !old.relatedToken) records.delete(key);
      break;
    }
  }
}
function matchTrack() {
  if (!s.song) return;
  const r = find(s.song.id);
  s.song.index = r?.tracks.findIndex((t) => t[2] === s.song.uri) ?? -1;
}
function queryPath(r) {
  return r.library
    ? '/api/library/item?' + new URLSearchParams({ uri: r.uri, profile_epoch: s.epoch, pressing: '1' })
    : '/api/album/tracks?album_id=' + encodeURIComponent(r.uri.split(':')[2]);
}
function inspect(r, force = false) {
  if (!r || r.program || !r.uri) return Promise.resolve(false);
  if (r.pending) return r.pending;
  if (!force && r.tracks.length && Date.now() - r.lastRead < (r.pressing ? 30000 : 300000))
    return Promise.resolve(true);
  const generation = scopeSerial;
  r.failure = '';
  r.pending = (async () => {
    try {
      const library = r.library;
      const res = await api(queryPath(r), null, 11500);
      if (!validScope(res, generation) || find(r.id) !== r) return false;
      if (!res.ok) {
        r.failure = res.status === 429 ? 'Try again in a minute' : 'Couldn’t read tracks';
        return false;
      }
      if (!library && r.library) {
        r.pending = null;
        return await inspect(r, true);
      }
      if (
        library ? res.data.item?.uri !== r.uri : identity('spotify:album:' + res.data.album_id) !== r.id
      )
        return false;
      setDetails(r, res.data);
      return r.tracks.length > 0;
    } catch {
      r.failure = 'Couldn’t read tracks';
      return false;
    } finally {
      r.pending = null;
    }
  })();
  return r.pending;
}
async function openRecord(id, dial = false) {
  const r = find(id);
  if (!r || !r.uri) {
    say('Waiting for album information');
    poll();
    return;
  }
  const loading = inspect(r);
  go('album', { record: id, side: sideFor(r) });
  const generation = scopeSerial;
  await loading;
  if (
    generation !== scopeSerial ||
    r !== find(id) ||
    s.record !== id ||
    !['album', 'info'].includes(s.view)
  )
    return;
  if (s.view === 'album') {
    if (s.song?.id === id && r.marks.length && s.song.index >= 0) s.side = sideFor(r);
    if (dial && canUseDial(r)) {
      handle('wheel');
      return;
    }
  }
  repaint();
  if (dial) say('Use the list for this track spacing.');
}
function sideFor(r) {
  return s.song?.id === r.id
    ? Math.max(
        0,
        r.marks.findIndex((m) => s.song.index >= m.from && s.song.index < m.to)
      )
    : 0;
}
function similar(r) {
  const also = Array.from(records.values()).filter(
    (a) => a.relatedToken && a.relatedToken === s.song?.uri
  );
  return [
    ...new Map(
      [
        r,
        ...catalogue.filter((a) => searchKey(a.artist) === searchKey(r.artist)),
        ...(s.song?.id === r.id ? also : []),
      ].map((a) => [a.id, a])
    ).values(),
  ];
}
async function artistAlbums() {
  const target = s.record;
  go('artist', { chunk: 0 });
  if (!s.song || target !== s.song.id) return;
  const song = s.song.uri,
    generation = scopeSerial;
  try {
    const r = await api('/api/artist/albums', null, 9000);
    if (!validScope(r, generation) || s.song?.uri !== song || !r.ok) return;
    for (const item of (r.data.albums || []).slice(0, 30)) {
      const a = baseRecord(item);
      if (!a.id.startsWith('a-')) continue;
      const seen = find(a.id);
      if (seen) seen.relatedToken = song;
      else {
        a.relatedToken = song;
        records.set(a.id, a);
      }
    }
    if (s.view === 'artist' && target === s.record) repaint();
  } catch {
    /* Existing records remain available. */
  }
}
function choices() {
  const limit = s.minutes * 60000;
  const items = catalogue
    .filter((r) => r.playable && r.duration > 0 && Math.round(r.duration * 1000) <= limit)
    .sort((a, b) => a.duration - b.duration || a.id.localeCompare(b.id));
  const list = [];
  for (let i = 0; i < items.length; i++) {
    const a = items[i],
      ms = Math.round(a.duration * 1000);
    if (s.num === 1) list.push({ ms, ids: [a.id] });
    else {
      let low = i + 1,
        high = items.length;
      while (low < high) {
        const mid = (low + high) >> 1;
        if (ms + Math.round(items[mid].duration * 1000) <= limit) low = mid + 1;
        else high = mid;
      }
      for (let j = low - 1; j > i && j >= low - 3; j--)
        list.push({ ms: ms + Math.round(items[j].duration * 1000), ids: [a.id, items[j].id] });
    }
  }
  return list.sort((a, b) => b.ms - a.ms).slice(0, 3);
}
function unchecked() {
  return catalogue.filter((r) => r.playable && !r.duration && !seenLengths.has(r.id));
}
function durationStatus() {
  const count = catalogue.filter((r) => r.duration && r.playable).length;
  return btn(
    'measure',
    lengthJob ? 'disabled' : '',
    'Check next six records',
    'duration-status',
    ico('timer') +
      label(
        count +
          ' timed · ' +
          (lengthJob ? 'Checking…' : unchecked().length ? 'Check 6 more' : 'Check again')
      )
  );
}
async function learnLengths(more = false) {
  if (lengthJob || !s.epoch) return;
  const generation = scopeSerial;
  lengthJob = {};
  if (s.view === 'fit') repaint();
  try {
    if (!catalogue.length) await refreshLibrary();
    if (generation !== scopeSerial || s.view !== 'fit') return;
    const res = await api(
      '/api/longplay/lengths?profile_epoch=' + encodeURIComponent(s.epoch),
      null,
      14000
    );
    if (!validScope(res, generation) || !res.ok) return;
    for (const r of catalogue) {
      const d = res.data.lengths?.[r.uri];
      if (Number.isSafeInteger(d) && d > 0) r.duration = d / 1000;
    }
    // A single bounded batch on first use. Further batches require a tap.
    if (more || catalogue.filter((r) => r.duration > 0).length < 2) {
      if (!unchecked().length && more) seenLengths.clear();
      const batch = unchecked().slice(0, 6);
      for (const r of batch) {
        if (generation !== scopeSerial || s.view !== 'fit') break;
        if (!(await inspect(r))) break;
        if (generation !== scopeSerial) break;
        seenLengths.add(r.id);
      }
    }
  } catch {
    if (generation === scopeSerial) say('Could not check more records.');
  } finally {
    if (generation === scopeSerial) {
      lengthJob = null;
      if (s.view === 'fit') {
        s.plan = 0;
        repaint();
      }
    }
  }
}
