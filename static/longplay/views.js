'use strict';
const $ = (q, base = document) => base.querySelector(q);
const $$ = (q, base = document) => Array.from(base.querySelectorAll(q));
const clamp = (x, min, max) => Math.max(min, Math.min(max, x));
const mod = (i, n) => ((i % n) + n) % n;
const pad = (x) => String(x).padStart(2, '0');
const time = (s) => Math.floor(s / 60) + ':' + pad(Math.floor(s % 60));
const escapeText = (s) =>
  String(s)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
const searchKey = (s) =>
  s
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase();
const find = (id) => records.get(id);
const allowed = () => catalogue;
const mixes = () => playlists;
const thumb = (r) => cover(r);
const rack = () =>
  s.group === 'all' ? catalogue : catalogue.filter((r) => r.groups.includes(s.group));
const focusRecord = () => {
  const a = rack();
  return a[mod(s.index, a.length)];
};
const current = () => nowRecord();
const track = () => [s.song.title, s.song.length];
const trackTime = (d) => (d > 0 ? time(d) : '—');
const stepNumber = (r, i) =>
  r.marks.length
    ? r.marks.map((m) => (i >= m.from && i < m.to ? m.letter + (i - m.from + 1) : '')).join('')
    : pad(i + 1);
const label = (t) => `<span>${escapeText(t)}</span>`;
const piece = (icon, text) => ico(icon) + label(text);
const btn = (action, attr, text, classes = '', inner = null) =>
  `<button class="${classes}" data-do="${action}" aria-label="${escapeText(text)}" ${attr || ''}>${inner === null ? escapeText(text) : inner}</button>`;
const round = (action, icon, text, classes = '') =>
  btn(action, '', text, 'round ' + classes, ico(icon));
const pill = (action, icon, text, classes = '') =>
  btn(action, '', text, 'pill ' + classes, icon ? piece(icon, text) : label(text));
const at = (x, y) => `style="left:${x}px;top:${y}px"`;
const position = (action, icon, text, x, y, classes = '') =>
  btn(action, at(x, y), text, 'plain centred ' + classes, piece(icon, text));
function cover(r, cls = '', grid = false) {
  const image = (grid && r?.gridImage) || r?.image;
  return `<span class="cover ${cls}" aria-hidden="true">${ico('player')}${image ? `<img alt="" referrerpolicy="no-referrer" decoding="async" src="${escapeText(image)}" />` : ''}</span>`;
}
const shell = (cls, html) =>
  `<section class="view ${cls}" data-view="${s.view}" style="--tint:${current().tint}">${html}</section>`;
const header = (title, action = 'player', icon = 'player', name = 'Return to player', left = 'back') =>
  `<header class="navbar">${round(left, 'back', 'Back')}<h1>${title}</h1>${round(action, icon, name)}</header>`;
const tab = (val, option, name, key) =>
  btn(
    key + ':' + option,
    'aria-pressed="' + (val === option) + '"',
    name,
    val === option ? 'active' : ''
  );
const mast = (copy) => `<div class="mast mono">${copy}</div>`;
const count = (a, b) => `<span class="counter mono">${pad(a)}<i>/</i>${pad(b)}</span>`;
function ticks(radius, num, big, small = 4, major = 10) {
  let d0 = '',
    d1 = '';
  for (let i = 0; i < num; i++) {
    const a = (i * 2 * Math.PI) / num,
      x = Math.sin(a),
      y = -Math.cos(a),
      main = i % big === 0,
      len = main ? major : small;
    const p = `M${(540 + radius * x).toFixed(2)} ${(540 + radius * y).toFixed(2)}l${(x * len).toFixed(2)} ${(y * len).toFixed(2)}`;
    if (main) d1 += p;
    else d0 += p;
  }
  return `<svg viewBox="0 0 1080 1080" class="ticks" fill="none" stroke="currentColor" aria-hidden="true"><path d="${d0}" stroke-width="1.8" opacity=".53"/><path d="${d1}" stroke-width="3"/></svg>`;
}
function arch(text, r = 480, id = 'mark') {
  return `<svg viewBox="0 0 1080 1080" aria-hidden="true" class="arch"><defs><path id="${id}" d="M${540 - r} 540 A${r} ${r} 0 0 1 ${540 + r} 540"/></defs><text><textPath href="#${id}" text-anchor="middle" startOffset="50%">${escapeText(text)}</textPath></text></svg>`;
}
function progress() {
  return `<div class="meter" aria-hidden="true"><div class="meter-bg"></div><div class="half right"><i></i></div><div class="half left"><i></i></div><b></b></div>`;
}
function disc(r, { small = false, sleeve = false, pure = false } = {}) {
  return `<div class="disc${small ? ' small' : ''}${sleeve ? ' intact' : ''}${pure ? ' pure' : ''}" aria-hidden="true">
   <div class="wax"></div>
   <div class="rotor">${sleeve ? '<div class="etched"></div>' : cover(r, 'image')}</div>
   <div class="glint"></div>
   ${sleeve ? cover(r, 'square') : `<div class="spindle"><i></i></div>`}
 </div>`;
}
function listen() {
  const r = current(),
    sleeve = s.art === 'sleeve',
    playingIndex = s.song.index;
  const id = stepNumber(r, playingIndex);
  const short = (text) => {
    const chars = Array.from(text);
    return chars.length > 40 ? chars.slice(0, 39).join('').trimEnd() + '…' : text;
  };
  const upper = [
    s.offline
      ? 'RECONNECTING'
      : s.buffering
        ? 'BUFFERING'
        : !s.play
          ? 'PAUSED'
          : r.format.toUpperCase(),
    short(r.title),
    s.song.index >= 0 ? id : '',
  ]
    .filter(Boolean)
    .join('   •   ');
  return shell(
    'listen dark ' +
      (sleeve ? 'uncut' : s.art === 'pure' ? 'print' : 'picture') +
      (!s.play ? ' paused' : '') +
      (r.preview ? ' custom-credits' : ''),
    `<button class="reveal" data-do="deck" aria-label="${escapeText(track()[0] + ' by ' + r.artist)}. Show playback controls">
    ${disc(r, { sleeve, pure: s.art === 'pure' })}
    <div class="shade"></div>
    ${arch(upper, 465, 'list-label')}
    <div class="nameplate"><h1 class="fit" data-max="${sleeve ? 66 : 84}">${escapeText(track()[0])}</h1><p>${escapeText(r.artist)}</p></div>
    <div class="grip"></div>
    ${progress()}
   </button>`
  );
}
function deck() {
  const r = current();
  const title = btn(
    'metadata',
    '',
    'Song details',
    'now-title',
    `<h1 class="fit" data-max="66">${escapeText(track()[0])}</h1><div>${escapeText(r.artist)}</div>`
  );
  return shell(
    'deck dark',
    `
    <div class="lamp" style="--tint:${r.tint}"></div>
    ${mast(`<i class="status-dot"></i>${s.offline ? 'OFFLINE' : s.buffering ? 'BUFFERING' : s.play ? 'NOW PLAYING' : 'PAUSED'}`)}
    ${btn('listen', '', 'Show full record', 'return-disc', disc(r, { sleeve: s.art === 'sleeve', pure: s.art === 'pure' }))}
    ${position('tracks', 'tracks', 'Tracks', 180, 355)}
    ${position('room', 'volume', 'Volume', 900, 355)}
    ${title}
    <div class="scrub"><time id="elapsed"></time><input type="range" id="seek" min="0" max="${track()[1]}" step="1" value="${s.pos}" aria-label="Track position"><time id="remaining"></time></div>
    <nav class="transport">
     ${position('browse', 'records', 'Records', 224, 875)}
     ${round('prev', 'prev', 'Previous track', 'transport-button previous')}
     ${round('toggle', s.play ? 'pause' : 'play', s.play ? 'Pause' : 'Play', 'transport-button toggle')}
     ${round('next', 'skip', 'Next track', 'transport-button forward')}
     ${position('menu', 'menu', 'Menu', 856, 875)}
    </nav>
   `
  );
}
function menu() {
  const options = [
    ['browse', 'records', 'Records'],
    ['search', 'search', 'Search'],
    ['fit', 'clock', 'Time finder'],
    ['stack', 'stack', 'Stack'],
    ['room', 'levels', 'Room'],
    [s.song ? 'tracks' : 'playlists', 'tracks', s.song ? 'Tracks' : 'Playlists'],
  ];
  const lines = options
    .map(
      (_, i) => `<line x1="540" x2="540" y1="65" y2="300" transform="rotate(${30 + i * 60} 540 540)"/>`
    )
    .join('');
  const nav = options
    .map(([id, icon, title], i) => {
      const a = (Math.PI * i) / 3;
      return position(
        id,
        icon,
        title,
        Math.round(540 + 356 * Math.sin(a)),
        Math.round(540 - 356 * Math.cos(a)),
        'slice'
      );
    })
    .join('');
  return shell(
    'menu paper',
    `${ticks(492, 180, 15, 7, 14)}
    <svg class="spokes" viewBox="0 0 1080 1080" aria-hidden="true" stroke="currentColor"><circle cx="540" cy="540" r="215" fill="none"/>${lines}</svg>
    ${nav}
    ${btn('player', '', 'Return to player', 'hub', (s.song ? disc(current(), { small: true, sleeve: true }) : disc({}, { small: true })) + '<span>' + (s.song ? 'Player' : 'Home') + '</span>')}
 `
  );
}
function shelf() {
  if (!rack().length) return emptyLibrary();
  const list = rack(),
    r = focusRecord(),
    n = list.length;
  const sides =
    s.art !== 'sleeve' && n >= 5 ? [-2, -1, 0, 1, 2] : n >= 3 ? [-1, 0, 1] : n === 2 ? [0, 1] : [0];
  let sleeves = sides
    .map((k) => {
      const v = list[mod(s.index + k, n)];
      const attr = `data-k="${k}" ${Math.abs(k) > 1 ? 'tabindex="-1" aria-hidden="true"' : ''}`;
      return btn(
        k ? 'turn:' + k : 'detail:' + v.id,
        attr,
        (k === 0 ? 'Inspect ' : k > 0 ? 'Next record, ' : 'Previous record, ') + v.title,
        'jacket',
        cover(v) + (s.art === 'sleeve' && k ? ico(k < 0 ? 'back' : 'next') : '')
      );
    })
    .join('');
  return shell(
    'shelf dark' + (s.art === 'sleeve' ? ' upright' : ''),
    `<div class="lamp" style="--tint:${r.tint}"></div>
    <div class="shelfhead">${round('back', 'back', 'Back')}${btn('groups', '', groups[s.group] + ', choose collection', 'group-title', label(groups[s.group]) + ico('down'))}${round('search', 'search', 'Search records')}</div>
    <div class="sequence">${count(mod(s.index, n) + 1, n)}</div>
    <div class="fan" aria-label="Swipe through records">${sleeves}</div>
    <div class="caption"><h1 class="fit" data-max="62">${escapeText(r.title)}</h1><p>${escapeText(r.artist)}${r.year ? ' · ' + r.year : ''}</p></div>
    <div class="shelfactions">${position('grid', 'grid', 'Grid', 290, 910)}
     ${pill('play:' + r.id, 'play', 'Play record', 'primary')}
     ${position('stack', 'stack', 'Stack', 790, 910)}</div>
    `
  );
}
function groupsView() {
  const list = Object.keys(groups).filter(
    (k) => k === 'all' || catalogue.some((r) => r.groups.includes(k))
  );
  return shell(
    'paper groups',
    header('Collections', 'refresh', 'reset', 'Refresh library') +
      `<div class="rows scroll">${list
        .map((g) => {
          const items = catalogue.filter((r) => g === 'all' || r.groups.includes(g));
          return btn(
            'group:' + g,
            '',
            groups[g],
            'item' + (g === s.group ? ' picked' : ''),
            cover(items[0]) +
              label(groups[g]) +
              `<small class="mono">${pad(items.length)}</small>` +
              ico(g === s.group ? 'ok' : 'next')
          );
        })
        .join(
          ''
        )}${btn('playlists', '', 'Playlists', 'item', cover(playlists[0]) + label('Playlists') + `<small class="mono">${pad(playlists.length)}</small>` + ico('next'))}</div>` +
      `<div class="inline group-bottom">${pill('surprise', 'shuffle', 'Pick for me', 'neutral')}${pill('vinyl', 'records', 'Edit vinyl', 'outline')}</div>`
  );
}
function gridView() {
  if (!rack().length) return emptyLibrary();
  const list = rack(),
    pages = Math.ceil(list.length / 6);
  const arr = list.slice(s.page * 6, (s.page + 1) * 6);
  return shell(
    'dark grid',
    header(groups[s.group], 'search', 'search', 'Search records') +
      `
  <div class="matrix">${arr.map((r) => btn('detail:' + r.id, '', r.title + ' by ' + r.artist, 'cell', cover(r, '', true) + label(r.title))).join('')}</div>
  <nav class="pager">${pages > 1 ? round('page:-1', 'back', 'Previous six records') + count(s.page + 1, pages) + round('page:1', 'next', 'Next six records') : pill('groups', 'records', 'Collections', 'outline')}</nav>`
  );
}
const previewLimit = 16;
function resultMatches(scope = [...allowed(), ...mixes()]) {
  const input = searchKey(s.query).trim();
  if (!input) return scope;
  const terms = input.split(/\s+/);
  return scope.filter((r) => {
    const text = searchKey(r.title + ' ' + r.artist);
    return terms.every((term) => text.includes(term));
  });
}
// The keyboard rerenders on every keystroke. Keep that preview small.
// Results still opens the complete list, including a distant album.
function resultList(results) {
  if (!results.length)
    return `<div class="no-results"><h2>No match here</h2><p>Try a shorter name or artist.</p></div>`;
  const preview = results
    .slice(0, previewLimit)
    .map((r) =>
      btn(
        (r.program ? 'mix:' : 'detail:') + r.id,
        '',
        'Inspect ' + r.title,
        'item',
        thumb(r) +
          `<span><strong>${escapeText(r.title)}</strong><small>${escapeText(r.artist)}</small></span>` +
          ico('next')
      )
    )
    .join('');
  if (results.length <= previewLimit) return preview;
  const more = 'See all ' + results.length + ' matches';
  return preview + btn('results', '', more, 'item more', label(more) + ico('next'));
}
function keys() {
  const rows = s.numeric ? ['1234567890', '-&/.,:!', '+?()#'] : ['QWERTYUIOP', 'ASDFGHJKL', 'ZXCVBNM'];
  const keySet = rows
    .map((r, i) => {
      const row = r
        .split('')
        .map((k) => btn('key:' + k, '', k, 'key'))
        .join('');
      return `<div class="keyline">${i === 2 ? btn('numbers', '', s.numeric ? 'ABC' : '123', 'key wide') : ''}${row}${i === 2 ? btn('erase', '', 'Delete', 'key wide', ico('erase')) : ''}</div>`;
    })
    .join('');
  return (
    keySet +
    `<div class="keyline">${btn('space', '', 'Space', 'key space')}${btn('results', '', 'Results', 'key finish')}</div>`
  );
}
function searchView() {
  return shell(
    'dark search',
    header('Search') +
      `
    <div class="query">${ico('search')}<span id="q"></span><i></i>${round('clear', 'close', 'Clear search')}</div>
    <div id="resultcopy" class="mono"></div>
    <div id="matches" class="scroll"></div>
    <div class="keys">${keys()}</div>
 `
  );
}
function refreshResults() {
  const q = $('#q');
  if (!q) return;
  q.textContent = s.query || 'Title or artist';
  q.classList.toggle('empty', !s.query);
  q.scrollLeft = q.scrollWidth;
  const scope = [...allowed(), ...mixes()];
  const entries = resultMatches(scope);
  const n = entries.length;
  const all = $('.key.finish');
  all.textContent = n > previewLimit ? 'All ' + n : 'Results';
  all.setAttribute('aria-label', n > previewLimit ? 'All ' + n + ' matches' : 'Results');
  $('#resultcopy').textContent =
    (n > previewLimit ? 'FIRST ' + previewLimit + '  ·  ' : '') +
    n +
    (n === 1 ? ' MATCH' : ' MATCHES') +
    '  /  ' +
    scope.length +
    ' ON DISPLAY';
  $('[data-do="clear"]').style.visibility = s.query ? 'visible' : 'hidden';
  $('#matches').innerHTML = resultList(entries);
  $('#matches').scrollTop = 0;
}
function matchesView() {
  const artist = s.view === 'artist';
  const entries = artist ? similar(find(s.record)) : resultMatches();
  return rowsView(
    artist ? 'By this artist' : 'Results',
    artist ? find(s.record).artist : s.query || 'All music',
    entries
  );
}
function detailHead(r) {
  return `<div class="albumhead">
    ${btn('info', '', 'Pressing and shelf notes', 'detail-cover', cover(r))}
    <div class="albumtitle">
      <div class="mono">${r.format.toUpperCase()} <i>·</i> ${r.year || ''} ${r.duration ? '· ' + trackTime(r.duration) : ''}</div>
      <h2 class="fit" data-max="63">${escapeText(r.title)}</h2>
      ${btn('artist', '', 'More by ' + r.artist, 'by', label(r.artist) + ico('next'))}
    </div>
  </div>`;
}
// A track should own at least a finger-width of arc. Adjacent labels
// need enough space for two 108px diameter button targets.
function canUseDial(r) {
  if (
    !r ||
    !r.complete ||
    r.tracks.length < 2 ||
    r.tracks.length > 24 ||
    !Number.isFinite(r.duration) ||
    r.duration <= 0
  )
    return false;
  const angles = r.tracks.map((t) => (2 * Math.PI * t[1]) / r.duration);
  return angles.every(
    (a, i) =>
      Number.isFinite(a) &&
      a * 432 >= 70 &&
      864 * Math.sin((a + angles[(i + 1) % angles.length]) / 4) >= 116
  );
}
function albumView() {
  const r = find(s.record);
  const marks = r.marks[s.side];
  const from = marks?.from || 0,
    to = marks?.to || r.tracks.length;
  const btns = r.marks.length
    ? r.marks.map((m, j) => tab(s.side, j, 'Side ' + m.letter, 'side')).join('')
    : `<span>${r.tracks.length} ${r.tracks.length === 1 ? 'track' : 'tracks'}</span>`;
  const rows = r.tracks
    .slice(from, to)
    .map(([name, d], j) => {
      const i = j + from,
        on = s.song?.id === r.id && s.song?.uri === r.tracks[i][2];
      return btn(
        'cue:' + i,
        '',
        'Play ' + name,
        'cut' + (on ? ' on' : ''),
        `<small class="mono">${stepNumber(r, i)}</small>${label(name)}<time>${trackTime(d)}</time>${ico(on && s.play ? 'wave' : 'play')}`
      );
    })
    .join('');
  const queued = s.stack.includes(r.id);
  return shell(
    'paper album',
    header('Record', 'info', 'info', 'Pressing and shelf notes') +
      detailHead(r) +
      `<div class="tabs">${btns}${canUseDial(r) ? btn('wheel', '', 'Open cue dial', 'bin mono', piece('player', 'Cue dial')) : ''}</div>
   <div class="cuts scroll" aria-label="Album tracks">${rows || noTracks(r)}</div>
   <div class="albumactions inline">
     ${pill('play:' + r.id + (from ? ':' + from : ''), 'play', from ? 'From ' + marks.letter + '1' : 'Play record', 'primary')}
     ${extraAction(r, queued)}
   </div>`
  );
}
function infoView() {
  const r = find(s.record),
    p = r.pressing;
  const fact = (k, v) =>
    v ? `<div class="fact"><span>${k}</span><strong>${escapeText(v)}</strong></div>` : '';
  const note = p?.unavailable
    ? 'Shelf notes unavailable.'
    : p?.changed
      ? 'Running order changed. Please check the side break.'
      : p?.note;
  return shell(
    'paper notes',
    header('Sleeve notes') +
      detailHead(r) +
      `<section class="scroll note-text">${fact('Title', r.title)}${fact('Artist', r.artist)}${fact('Released', r.release)}${fact('Label', r.label)}
  ${fact('Running time', r.duration ? time(r.duration) : '')}${fact('Shelf', p?.shelf)}${fact('First on side B', r.marks.length ? r.tracks[p.side_b]?.[0] : '')}
  ${note ? `<p>${escapeText(note)}</p>` : ''}${r.tracks.map(([t], i) => fact(stepNumber(r, i), t)).join('')}</section>` +
      `<div class="inline notes-buttons">${pill('back', 'tracks', 'Track list', 'neutral')}${p ? pill('pressing', 'edit', 'Edit pressing', 'outline') : pill('spotify', 'arrow', 'Open Spotify', 'outline')}</div>`
  );
}
function fitView() {
  const list = choices(),
    choice = list[mod(s.plan, list.length || 1)];
  let results = '';
  if (choice) {
    const picks = choice.ids.map(find);
    const remain = s.minutes * 60 - choice.ms / 1000;
    const covers = picks
      .map((r) =>
        btn(
          'detail:' + r.id,
          '',
          'Inspect ' + r.title,
          'pick',
          cover(r) + `<span>${escapeText(r.title)}</span><time>${time(r.duration)}</time>`
        )
      )
      .join('');
    results = `<div class="choices ${picks.length === 1 ? 'solo' : ''}">${covers}</div>
    ${list.length > 1 ? round('option:-1', 'back', 'Previous suggestion', 'centred opt-l') + round('option:1', 'next', 'Next suggestion', 'centred opt-r') : ''}
    <div class="summary"><b>${time(choice.ms / 1000)}</b> of music <i>·</i> ${time(remain)} left</div>
    ${pill('addplan', 'stack', s.num === 1 ? 'Add to stack' : 'Stack both', 'primary centred take')}
    `;
  } else
    results = `<div class="nofit">${ico('clock')}<h2>No full ${s.num === 2 ? 'pair' : 'record'} fits</h2><p>${catalogue.some((r) => r.duration) ? 'Try a longer slot or check more records.' : 'Check some records to start finding music.'}</p></div>`;
  return shell(
    'paper fit',
    header('Time finder') +
      `
    <div class="budget">${round('mins:-5', 'minus', 'Five minutes less')}<div><b>${s.minutes}</b> min</div>${round('mins:5', 'plus', 'Five minutes more')}</div>
    <div class="segment fitseg">${tab(s.num, 1, 'One record', 'num')}${tab(s.num, 2, 'Double bill', 'num')}</div>
    ${durationStatus()}${results}`
  );
}
function stackView() {
  const items = s.stack.map(find);
  const total = items.reduce((a, r) => a + r.duration, 0);
  const status = items.length === 1 ? 'record' : 'records';
  const rows = items
    .map((r, i) => {
      const info = `${cover(r)}<span><strong>${escapeText(r.title)}</strong><small>${escapeText(r.artist)} · ${trackTime(r.duration)}</small></span>`;
      const move =
        items.length > 1
          ? round(
              (i ? 'move:' : 'lower:') + i,
              i ? 'up' : 'down',
              'Move ' + r.title + (i ? ' up' : ' down'),
              'move'
            )
          : '';
      return `<div class="stackrow">${btn('detail:' + r.id, '', 'Inspect ' + r.title, 'open-stack', info)}${move}${round('remove:' + r.id, 'close', 'Remove ' + r.title, 'remove')}</div>`;
    })
    .join('');
  const action = items.length
    ? `<div class="stack-actions"><div id="receipt" role="status">${escapeText(s.problem) || (s.blocked.includes(s.stack[0]) ? 'Check the queue before adding again.' : 'Draft only · Send one record at a time')}</div>
   ${btn('send', s.blocked.includes(s.stack[0]) ? 'disabled' : '', 'Queue first record', 'pill primary', piece('stack', 'Queue first record'))}</div>`
    : '';
  const success = s.problem.startsWith('Added ');
  const body = items.length
    ? `<div class="order">${rows}${items.length < 4 ? btn('browse', '', 'Add another record', 'item stackmore', piece('plus', 'Browse more records')) : ''}</div>${action}`
    : `<div class="empty-stack"><div class="stack-art" aria-hidden="true">${success ? ico('ok') : ico('stack')}</div>
    <h2>${success ? 'Sent to the queue' : 'Build a stack'}</h2>
    <p>${success ? escapeText(s.problem) + '. Your stack is clear.' : 'Keep up to four records here. Nothing plays until you choose.'}</p>
    <div class="inline">${pill('browse', 'records', 'Records', 'primary')}${pill('fit', 'clock', 'Time finder', 'outline')}</div></div>`;
  return shell(
    'dark stack',
    header('Stack') +
      `
   ${items.length ? `<div class="stack-total">${items.length} ${status} <i>·</i> ${items.every((r) => r.duration) ? time(total) + ' total' : 'Draft'}</div>` : ''}
   ${body}`
  );
}
function sendView() {
  const r = find(s.stack[0]);
  if (!r) return stackView();
  return shell(
    'paper send',
    header('Queue record') +
      `
  <div class="confirm-body">${cover(r)}
   <h2 class="fit" data-max="55">${escapeText(r.title)}</h2><p>Send ${r.tracks.length || 'all'} tracks to the end of the queue in order?${s.stack.length > 1 ? ' Other records stay here.' : ''}</p>
  </div>
  <div class="albumactions inline">${pill('back', '', 'Cancel', 'outline')}${pill('confirm', 'ok', 'Send record', 'primary')}</div>
  `
  );
}
function levelRow(name, icon, title, step) {
  const n = s[name],
    count = 100 / step;
  const parts = Array.from(
    { length: count },
    (_, i) => `<b class="${i * step < n ? 'filled' : ''}"></b>`
  ).join('');
  return `<section class="channel ${name}">
   <div class="level-name">${ico(icon)}${title}<output id="${name}-value" class="mono">${n == null ? '—' : n + '%'}</output></div>
   <div class="steps">${round('level:' + name + ':-' + step, 'minus', 'Decrease ' + title.toLowerCase())}
     <div class="rail" role="slider" tabindex="0" data-level="${name}" aria-label="${title}" aria-valuemin="${name === 'brightness' ? 10 : 0}" aria-valuemax="100" aria-valuenow="${n}">${parts}</div>
     ${round('level:' + name + ':' + step, 'plus', 'Increase ' + title.toLowerCase())}
   </div>
  </section>`;
}
function standbyView() {
  const date = new Date();
  return shell(
    'dark standby',
    `<button class="wake" data-do="wake" aria-label="Wake and browse">
    ${ticks(465, 60, 5, 8, 23)}
    <div class="moon">${ico('moon')}<span id="standbydate" class="mono">${dateText(date)}</span></div>
    <div id="standbytime" data-minute="${Math.floor(date.getTime() / 60000)}">${clockText(date)}</div>
    <div class="waiting">${ico('records')}<span>Touch to wake</span></div>
    <div class="grip"></div>
   </button>`
  );
}
function dateText(date) {
  return exact
    ? 'SAT   26   DEC'
    : new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: '2-digit', month: 'short' })
        .format(date)
        .replaceAll(',', '')
        .toUpperCase();
}
function clockText(date) {
  return exact ? '21:08' : date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
}
function cueView() {
  const r = find(s.record);
  let totals = [0],
    sum = 0;
  for (const [, length] of r.tracks) {
    sum += length;
    totals.push(sum);
  }
  const circle = (at, length, kind, i) =>
    `<circle data-band="${i}" class="${kind}" cx="540" cy="540" r="437" pathLength="${sum}" transform="rotate(${(360 * at) / sum - 90} 540 540)" stroke-dasharray="${length - 3} ${sum - length + 3}" />`;
  const gaps = totals
    .slice(0, -1)
    .map((start, i) => circle(start + 1.5, totals[i + 1] - start, 'band', i))
    .join('');
  const arcs = totals
    .slice(0, -1)
    .map((start, i) => circle(start + 1.5, totals[i + 1] - start, 'outline-band', i))
    .join('');
  const separators = totals
    .slice(0, -1)
    .map(
      (start) =>
        `<line x1="540" x2="540" y1="19" y2="182" stroke="#070808" stroke-width="5" transform="rotate(${(360 * start) / sum} 540 540)"/>`
    )
    .join('');
  const buttons = r.tracks
    .map(([title, d], i) => {
      const a = (2 * Math.PI * (totals[i] + d / 2)) / sum;
      return btn(
        'mark:' + i,
        at(540 + 432 * Math.sin(a), 540 - 432 * Math.cos(a)),
        'Preview ' + title,
        'centred track-index mono',
        label(stepNumber(r, i))
      );
    })
    .join('');
  return shell(
    'dark cue',
    `<div class="disc"><div class="wax"></div></div>
  <div class="wheel">
   <svg viewBox="0 0 1080 1080" class="bands" fill="none" aria-hidden="true">${gaps}${arcs}${separators}</svg>
   ${ticks(487, 180, 5, 7, 15)}
   ${buttons}
  </div>
  <div class="record-label">
    <div class="mono cue-head">NEEDLE DROP</div>
    ${cover(r)}
    ${round('back', 'close', 'Exit cue dial', 'cue-exit')}
    <div class="cue-title" aria-live="polite"><h1 id="cue-name" class="fit" data-max="58"></h1><p id="cue-meta"></p></div>
    ${pill('needle', 'play', 'Play from here', 'primary cue-play')}
    <div class="cue-hint">Drag the outer ring</div>
  </div>`
  );
}

function welcomeView() {
  return shell(
    'dark welcome',
    `<div class="lamp"></div>${arch(s.offline ? 'RECONNECTING' : 'LONGPLAY   •   LISTENING ROOM', 468)}
   ${btn('browse', '', 'Browse records', 'hero-disc', disc({}))}
   <h1>${s.offline ? 'Receiver offline' : 'Choose a record'}</h1>
   <nav class="inline home-buttons">${pill('browse', 'records', 'Records', 'primary')}${pill('menu', 'menu', 'Menu', 'outline')}</nav>
   ${round('room', 'levels', 'Room', 'centred home-room')}${round('search', 'search', 'Search', 'centred home-search')}`
  );
}
function emptyLibrary() {
  const pending = !!crateTask;
  return shell(
    'dark empty',
    header('Records', 'groups', 'records', 'Collections') +
      `<div class="who">${ico('records')}<h2>${pending ? 'Opening your shelves…' : playlists.length ? 'Playlists are available' : 'Your record shelf'}</h2>
    <p>${pending ? 'This can take a few seconds.' : s.offline ? 'Reconnecting to the receiver.' : playlists.length ? 'Explore your playlists or add a record to Vinyl.' : 'Use Spotify Connect or link a library in Settings.'}</p></div>
    <div class="inline albumactions">${pill(playlists.length ? 'playlists' : 'owner', 'person', playlists.length ? 'Playlists' : 'Settings', 'primary')}${pill('refresh', 'reset', 'Refresh', 'outline')}</div>`
  );
}
function noTracks(r) {
  return `<div class="no-cuts"><strong>${r.pending ? 'Reading the sleeve…' : escapeText(r.failure || 'No track list yet')}</strong>
   ${r.pending ? '' : pill('retry', 'reset', 'Try again', 'outline')}</div>`;
}
function extraAction(r, queued) {
  if (!r.library) return pill('spotify', 'arrow', 'Open Spotify', 'outline');
  return pill(
    queued ? 'stack' : 'add:' + r.id,
    queued ? 'ok' : 'stack',
    queued ? 'In stack' : 'Stack',
    'outline'
  );
}
function rowsView(title, subtitle, rows) {
  const pages = Math.max(1, Math.ceil(rows.length / 16));
  s.chunk = clamp(s.chunk || 0, 0, pages - 1);
  const list = rows.slice(16 * s.chunk, 16 * s.chunk + 16);
  const html = list
    .map((r) =>
      btn(
        (r.program ? 'mix:' : 'detail:') + r.id,
        '',
        'Inspect ' + r.title,
        'item',
        thumb(r) +
          `<span><strong>${escapeText(r.title)}</strong><small>${escapeText(r.artist) || 'Playlist'}</small></span>` +
          ico('next')
      )
    )
    .join('');
  return shell(
    'dark results',
    header(title, 'search', 'search', 'Search all music') +
      `<div class="overline">${escapeText(subtitle)}</div>
    <div class="rows scroll">${html || `<p class="no-cuts">${crateTask ? 'Loading…' : 'No results on the display'}</p>`}</div>
    <nav class="pager">${pages > 1 ? round('chunk:-1', 'back', 'Previous page') + count(s.chunk + 1, pages) + round('chunk:1', 'next', 'Next page') : pill('groups', 'records', 'Collections', 'outline')}</nav>`
  );
}
function playlistsView() {
  const source = s.listSource;
  const list = playlists.filter((r) => !source || r.groups.includes(source));
  const choices = ['', 'yours', 'made_for_you', 'house'].filter(
    (id) => !id || playlists.some((r) => r.groups.includes(id))
  );
  return rowsView('Playlists', '', list).replace(
    '<div class="overline"></div>',
    `<div class="segment sources">${choices.map((k) => tab(source, k, { '': 'All', yours: 'Yours', house: 'House', made_for_you: 'For you' }[k], 'lists')).join('')}</div>`
  );
}
function playlistView() {
  const r = find(s.mixChoice);
  return shell(
    'dark mix',
    header('Playlist') +
      `<div class="playlist-detail scroll">${cover(r)}
  <h2>${escapeText(r.title)}</h2><p>${escapeText(r.artist)}</p></div>
  ${pill('play:' + r.id, 'play', 'Play playlist', 'primary centred mixplay')}`
  );
}
function roomView() {
  return shell(
    'dark room',
    header('Room') +
      levelRow('volume', 'volume', 'Volume', 5) +
      levelRow('brightness', 'light', 'Screen', 10) +
      `<section class="channel lights"><div class="level-name">${ico('bulb')}Listening room</div>
     <div class="inline links">${pill('lights', 'light', 'Lights', 'outline')}${pill('owner', 'person', 'People', 'outline')}${radioEnabled ? pill('radio', 'wave', 'Radio', 'outline') : ''}</div>
    </section><div class="roomlinks inline">${pill('display', 'player', 'Display', 'primary')}${pill('device', 'levels', 'Device', 'outline')}</div>`
  );
}
function displayView() {
  return shell(
    'dark display-view',
    header('Display') +
      `<div class="examples">${['sunburst', 'lacquer']
        .map((k) =>
          btn(
            'finish:' + k,
            'aria-pressed="' + (s.finish === k) + '"',
            k === 'sunburst' ? 'Sunburst' : 'Black vinyl',
            'example ' + k + (s.finish === k ? ' selected' : ''),
            disc(current(), { sleeve: true }) + label(k === 'sunburst' ? 'Sunburst' : 'Black vinyl')
          )
        )
        .join('')}</div>
    <div class="speed-label">Record speed</div><div class="segment speeds">${tab(s.motion, 'slow', 'Slow', 'motion')}${tab(s.motion, 'record', current().format === 'Single' ? '45 rpm' : '33⅓ rpm', 'motion')}${tab(s.motion, 'still', 'Still', 'motion')}</div>
    <p>${reduced.matches ? 'Reduced motion is on.' : 'The sleeve stays upright as the vinyl turns.'}</p>
    ${pill('listen', 'player', s.song ? 'Show record' : 'Home', 'primary centred show-record')}`
  );
}
function deviceView() {
  const row = (target, icon, title, status) =>
    btn(target, '', title, 'item', ico(icon) + label(title) + `<small>${status}</small>` + ico('next'));
  return shell(
    'paper device',
    header('Device') +
      `<div class="devlead"><div class="mono">LONGPLAY</div><h2>Listening room</h2><p>${s.offline ? 'Reconnecting' : s.profile === 'linked' ? 'Library linked' : 'Spotify Connect'}</p></div>
     <div class="device-items">
      ${row('settings', 'levels', 'Settings', 'Device')}
      ${row('refresh', 'reset', 'Refresh library', catalogue.length + ' records')}
      ${row('standby', 'moon', 'Clock', 'Standby')}
      ${row('classic', 'player', 'Classic player', 'Switch')}
     </div><p class="device-note">${escapeText(loadState) || 'Changing the interface keeps your music playing.'}</p>`
  );
}
function askView() {
  const classic = s.view === 'classic';
  return shell(
    'paper change',
    header(classic ? 'Player' : 'Radio') +
      `<div class="who">${ico(classic ? 'player' : 'wave')}<h2>${classic ? 'Use Classic?' : 'Interdimensional Radio'}</h2><p>${classic ? 'Return to Longplay in Settings under Device. The current draft will clear.' : 'Spotify will pause while the radio has the display. Close the radio to come back.'}</p></div>
  <div class="albumactions inline">${pill('back', '', 'Cancel', 'outline')}${pill(classic ? 'useClassic' : 'startRadio', 'ok', classic ? 'Use Classic' : 'Start radio', 'primary')}</div>`
  );
}
function metadataView() {
  const song = s.song;
  return shell(
    'paper notes',
    header('Now playing') +
      `<div class="full-meta scroll">${cover(current())}<h2>${escapeText(song.title)}</h2><p>${escapeText(song.artist)}</p><p>${escapeText(song.album.title)}</p></div>
   <nav class="albumactions inline">${pill('tracks', 'tracks', 'Tracks', 'primary')}${pill('spotify', 'arrow', 'Open Spotify', 'outline')}</nav>`
  );
}
function aboutSpotify() {
  const before = historyStack.at(-1)?.view;
  if (before === 'mix') return find(s.mixChoice)?.uri;
  if (['info', 'cue', 'album', 'artist'].includes(before)) return find(s.record)?.uri;
  if (before === 'shelf') return focusRecord()?.uri;
  if (['listen', 'deck', 'menu', 'metadata'].includes(before)) return s.song?.uri;
  return '';
}
function spotifyView() {
  const uri = aboutSpotify(),
    m = ids.exec(uri);
  const url = 'https://open.spotify.com/' + (m ? m[1] + '/' + m[2] : '');
  const code = qrcode(0, 'M');
  code.addData(url);
  code.make();
  return shell(
    'paper spotify',
    header('Open Spotify') +
      `<div id="open-code">${code.createSvgTag(6, 18, 'Spotify')}</div>
   <p>Scan with your phone to open ${m ? 'this ' + m[1] : 'Spotify'}.</p>${pill('back', 'back', 'Back', 'neutral centred qr-back')}`
  );
}
function brand() {
  if (
    ['welcome', 'standby', 'device', 'room', 'display', 'classic', 'radio', 'spotify'].includes(s.view)
  )
    return '';
  return btn(
    'spotify',
    '',
    'Open Spotify',
    'source-brand',
    '<img alt="Spotify" src="/static/longplay/spotify-' +
      ($('.paper', panel) || s.view === 'cue' ? 'black' : 'white') +
      '.svg">'
  );
}
