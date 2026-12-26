'use strict';
const root = document.documentElement,
  panel = $('#panel'),
  frame = $('#frame'),
  screenEl = $('#screen'),
  reduced = matchMedia('(prefers-reduced-motion:reduce)'),
  radioEnabled = root.dataset.radio === 'yes',
  exact = false;
function startState() {
  return {
    view: 'welcome',
    play: false,
    pos: 0,
    profile: '',
    epoch: '',
    song: null,
    art: 'sleeve',
    motion: root.dataset.speed,
    finish: root.dataset.finish,
    volume: null,
    brightness: null,
    lightOK: false,
    group: 'all',
    index: 0,
    page: 0,
    chunk: 0,
    listSource: '',
    record: '',
    side: 0,
    cue: 0,
    minutes: 60,
    num: 1,
    plan: 0,
    mixChoice: '',
    query: '',
    numeric: false,
    stack: [],
    blocked: [],
    problem: '',
    offline: false,
    buffering: false,
  };
}
let s = startState(),
  historyStack = [],
  idleTimer,
  noticeTimer,
  locking = false,
  previousView = '',
  touch = null,
  held = false;
const screens = {
  welcome: welcomeView,
  metadata: metadataView,
  spotify: spotifyView,
  classic: askView,
  radio: askView,
  mix: playlistView,
  playlists: playlistsView,
  cue: cueView,
  stack: stackView,
  send: sendView,
  room: roomView,
  device: deviceView,
  display: displayView,
  standby: standbyView,
  album: albumView,
  info: infoView,
  fit: fitView,
  search: searchView,
  artist: matchesView,
  results: matchesView,
  listen,
  deck,
  menu,
  shelf,
  grid: gridView,
  groups: groupsView,
};

function fitWindow() {
  const d = Math.min(innerWidth, innerHeight);
  frame.style.width = frame.style.height = d + 'px';
  screenEl.style.setProperty('--zoom', d / 1080);
}
function now() {
  if (!s.song) return;
  const p = clamp(s.pos / Math.max(1, track()[1]), 0, 1);
  const ring = $('.meter', panel);
  if (ring) {
    $('.right', ring).classList.toggle('moving', p < 0.5 && s.play);
    $('.left', ring).classList.toggle('moving', p >= 0.5 && s.play);
    $('.right i', ring).style.transform = 'rotate(' + Math.min(180, p * 360) + 'deg)';
    $('.left i', ring).style.transform = 'rotate(' + Math.max(0, p * 360 - 180) + 'deg)';
    $('b', ring).style.transform = 'rotate(' + p * 360 + 'deg)';
  }
  const input = $('#seek');
  if (input) {
    input.value = Math.floor(s.pos);
    input.style.setProperty('--rate', 100 * p + '%');
    $('#elapsed').textContent = time(s.pos);
    $('#remaining').textContent = '−' + time(track()[1] - s.pos);
    input.setAttribute('aria-valuetext', time(s.pos) + ' of ' + time(track()[1]));
  }
}
function fitText() {
  for (const el of $$('.fit[data-max]', panel)) {
    const size = Number(el.dataset.max || 60);
    el.classList.remove('wrap-two');
    el.style.fontSize = size + 'px';
    if (el.scrollWidth <= el.clientWidth || !el.clientWidth) continue;
    const fit = Math.floor((size * el.clientWidth) / el.scrollWidth) - 1;
    const parent = el.parentElement;
    const cap = parent.matches('.nameplate')
      ? s.art === 'sleeve'
        ? 37
        : 44
      : parent.matches('.albumtitle')
        ? 37
        : 32;
    if (fit < cap) {
      el.classList.add('wrap-two');
      let two = Math.max(28, cap);
      el.style.fontSize = two + 'px';
      while (el.scrollHeight > el.clientHeight + 3 && two > 28) {
        two -= 2;
        el.style.fontSize = two + 'px';
      }
    } else el.style.fontSize = clamp(fit, 30, size) + 'px';
  }
  for (const el of $$('.nameplate p,.now-title div,.caption p,.cue-title p', panel)) {
    el.style.fontSize = '';
    if (el.clientWidth && el.scrollWidth > el.clientWidth) {
      const px = parseFloat(getComputedStyle(el).fontSize);
      el.style.fontSize = Math.max(25, Math.floor((px * el.clientWidth) / el.scrollWidth) - 1) + 'px';
    }
  }
  // Only if lettering reaches the narrow ring of moving ticks, dim the
  // portion of vinyl below the intact jacket. Measure once after fitting.
  const sleeve = $('.listen.uncut', panel);
  if (sleeve) {
    const box = sleeve.getBoundingClientRect();
    const x = box.left + box.width / 2,
      y = box.top + box.height / 2;
    const bounds = document.createRange();
    const reachesTicks = $$('.nameplate h1,.nameplate p', sleeve).some((el) => {
      bounds.selectNodeContents(el);
      const text = bounds.getBoundingClientRect();
      return (
        Math.hypot(Math.max(text.right - x, x - text.left), text.bottom - y) >= (box.width * 394) / 1080
      );
    });
    sleeve.classList.toggle('wide-credits', reachesTicks);
  }
}

function arm() {
  clearTimeout(idleTimer);
  if (s.view === 'deck' && s.play && !s.offline)
    idleTimer = setTimeout(() => {
      if (touch || held || command || locking || panel.querySelector('button:focus-visible'))
        return arm();
      home('listen');
    }, 8000);
}
function ensureView() {
  if (['listen', 'deck', 'metadata'].includes(s.view) && !s.song) s.view = 'welcome';
  if (['album', 'info', 'cue', 'artist'].includes(s.view) && !find(s.record)) s.view = 'shelf';
  if (s.view === 'cue' && !canUseDial(find(s.record))) s.view = 'album';
  if (s.view === 'mix' && !find(s.mixChoice)) s.view = 'playlists';
  if (s.view === 'send' && !s.stack.length) s.view = 'stack';
  if (!rack().length) s.group = 'all';
  if (s.view === 'grid') s.page = clamp(s.page, 0, Math.max(0, Math.ceil(rack().length / 6) - 1));
}
function repaint() {
  const offset = $$('.scroll', panel).map((el) => el.scrollTop);
  render();
  $$('.scroll', panel).forEach((el, i) => {
    if (offset[i]) el.scrollTop = offset[i];
  });
}
function layFan(dx = 0) {
  for (const el of $$('.fan .jacket')) {
    const k = Number(el.dataset.k);
    el.classList.toggle('ready-to-turn', Math.abs(dx) > 0.2 && Math.sign(dx) === -k);
  }
}
function say(t) {
  clearTimeout(noticeTimer);
  const el = $('#notice');
  el.textContent = t;
  el.classList.toggle('show', !!t);
  if (t) noticeTimer = setTimeout(() => el.classList.remove('show'), 2800);
}
function render(direction = 0) {
  ensureView();
  if (!command && s.view !== previousView) say('');
  const view = screens[s.view] || screens.listen;
  const focused = panel.contains(document.activeElement);
  const active = document.activeElement?.dataset.do;
  readMotor();
  panel.classList.toggle('fixed-art', s.art === 'sleeve');
  panel.innerHTML = view();
  const source = brand();
  if (source) panel.insertAdjacentHTML('beforeend', source);
  if (s.view === 'room') paintLevels();
  if (s.view === 'listen' || s.view === 'deck') {
    for (const el of $$('[data-do=toggle],[data-do=prev],[data-do=next],#seek', panel))
      el.disabled = s.offline || (el.id === 'seek' && (!s.song.length || !s.song.uri));
  }
  if (s.view === 'send' && locking) $('[data-do="confirm"]').disabled = true;
  if (s.view === 'album' && !find(s.record).playable)
    $$('.cut,.albumactions button', panel).forEach((el) => (el.disabled = true));
  if (s.view === 'shelf' && focusRecord() && !focusRecord().playable)
    $('.shelfactions .primary').disabled = true;

  prepareNextGrid();
  if (s.view === 'search') refreshResults();
  if (s.view === 'cue') mark(s.cue || 0);
  if (s.view === 'album') {
    const cut = $('.cuts .cut.on');
    if (cut && cut.offsetTop + cut.offsetHeight > cut.parentNode.clientHeight)
      cut.parentNode.scrollTop = Math.max(0, cut.offsetTop - cut.offsetHeight);
  }
  const prior = previousView;
  if (s.view === 'shelf') {
    const offset = typeof direction === 'number' && prior === 'shelf' ? direction : 0;
    if (offset && !reduced.matches && !exact) {
      layFan(offset);
      void $('.fan').offsetHeight;
      layFan(0, true);
    } else layFan();
  }
  enter(prior);
  if (focused) {
    const ref = s.view === prior && $$('button[data-do]', panel).find((el) => el.dataset.do === active);
    (ref || screenEl).focus({ preventScroll: true });
  }
  previousView = s.view;
  fitText();
  now();
  motor();
  syncLight();
  arm();
}
function snapshot() {
  const snap = Object.fromEntries(
    [
      'view',
      'record',
      'mixChoice',
      'chunk',
      'listSource',
      'cue',
      'side',
      'query',
      'numeric',
      'page',
      'index',
      'group',
      'plan',
      'num',
      'minutes',
    ].map((k) => [k, s[k]])
  );
  snap.offsets = $$('.scroll', panel).map((el) => el.scrollTop);
  return snap;
}
function go(view, changes = {}) {
  if (s.view !== view) {
    historyStack.push(snapshot());
    if (historyStack.length > 15) historyStack.shift();
  }
  Object.assign(s, changes, { view });
  render();
}
function home(view = 'deck') {
  historyStack = [];
  s.view = view;
  render();
}
function back() {
  const prev = historyStack.pop();
  if (!prev) {
    home(s.song ? 'deck' : 'welcome');
    return;
  }
  const { offsets, ...state } = prev;
  Object.assign(s, state);
  render();
  $$('.scroll', panel).forEach((el, i) => {
    el.scrollTop = offsets[i] || 0;
  });
}
function jump(delta) {
  if (!rack().length) return;
  s.index = mod(s.index + delta, rack().length);
  render(delta);
}
function refreshClock() {
  if (s.view !== 'standby' || exact || document.hidden) return;
  const date = new Date(),
    minute = String(Math.floor(date.getTime() / 60000));
  const timeEl = $('#standbytime');
  if (timeEl.dataset.minute === minute) return;
  timeEl.dataset.minute = minute;
  timeEl.textContent = clockText(date);
  $('#standbydate').textContent = dateText(date);
}

function playbackChanged() {
  if (['listen', 'deck', 'menu', 'display', 'device', 'metadata'].includes(s.view)) {
    render();
    return;
  }
  if (s.view === 'album') {
    const r = find(s.record);
    for (const row of $$('.cuts .cut', panel)) {
      const i = Number(row.dataset.do.split(':')[1]);
      const active = s.song?.id === r.id && r.tracks[i]?.[2] === s.song?.uri;
      row.classList.toggle('on', active);
      const icon = $('.ico', row);
      if (icon) icon.outerHTML = ico(active && s.play ? 'wave' : 'play');
    }
  }
  motor();
}
async function setting(patch) {
  if (locking) return;
  locking = true;
  try {
    const reply = await api('/api/longplay/display', patch);
    if (!reply.ok) throw Error();
    if (reply.data.player === 'classic' && patch.player) {
      location.replace('/');
      return;
    }
    const { speed, finish } = reply.data;
    s.motion = root.dataset.speed = speed;
    s.finish = root.dataset.finish = finish;
    render();
  } catch {
    say('Couldn’t save the setting. Check Device.');
  } finally {
    locking = false;
  }
}
async function launchRadio() {
  if (!radioEnabled || locking) return;
  locking = true;
  say('Opening radio…');
  try {
    const r = await api('/api/radio/start', {}, 11000);
    if (!r.ok) throw Error();
  } catch {
    say('Couldn’t confirm radio startup.');
  } finally {
    locking = false;
  }
}
function addToStack(ids) {
  if (ids.some((id) => !allowed().some((r) => r.id === id))) return;
  const blocked = ids.some((k) => s.blocked.includes(k));
  if (blocked) {
    say('Check the queue before adding this record again.');
    return;
  }
  const next = [...new Set([...s.stack, ...ids])];
  if (next.length > 4) {
    say('Four records fit. Make room in Stack first.');
    return;
  }
  const n = next.length - s.stack.length;
  s.stack = next;
  s.problem = '';
  go('stack');
  if (n === 0) say('Already in your stack');
}
function changeQuery(text) {
  s.query = text.slice(0, 48);
  refreshResults();
}
function handle(command) {
  if (locking || !command) return;
  lastActivity = performance.now();
  arm();
  const [key, val, extra] = command.split(':');
  const n = Number(val);
  switch (key) {
    case 'toggle':
    case 'prev':
    case 'next':
      transport(key);
      break;
    case 'back':
      back();
      break;

    case 'player':
    case 'deck':
      home(s.song ? 'deck' : 'welcome');
      break;
    case 'listen':
      home(s.song ? 'listen' : 'welcome');
      break;
    case 'wake':
      home(s.song ? 'deck' : 'welcome');
      break;
    case 'standby':
      home('standby');
      break;
    case 'browse':
      checkLibrary();
      go('shelf');
      break;
    case 'mix':
      go('mix', { mixChoice: val });
      break;
    case 'playlists':
      checkLibrary();
      go('playlists', { chunk: 0, listSource: '' });
      break;
    case 'lists':
      s.listSource = val;
      s.chunk = 0;
      render();
      break;
    case 'chunk': {
      const count = Number($('.pager .counter')?.textContent.split('/').at(-1)) || 1;
      s.chunk = mod(s.chunk + n, count);
      render();
      break;
    }
    case 'room':
      go('room');
      readLight();
      poll();
      break;
    case 'groups':
    case 'device':
      checkLibrary();
      go(key);
      break;
    case 'menu':
    case 'display':
    case 'info':
    case 'radio':
    case 'classic':
    case 'send':
    case 'metadata':
    case 'spotify':
      go(key);
      break;
    case 'owner':
      location.assign('/owner#library');
      break;
    case 'lights':
      location.assign('/owner#lighting');
      break;
    case 'settings':
      location.assign('/owner#health');
      break;
    case 'vinyl':
      location.assign('/?classic=1&view=records&from=longplay');
      break;
    case 'pressing':
      location.assign('/longplay/pressings?record=' + encodeURIComponent(find(s.record).uri));
      break;
    case 'refresh':
      refreshLibrary(true);
      poll();
      break;
    case 'useClassic':
      setting({ player: 'classic' });
      break;
    case 'startRadio':
      launchRadio();
      break;
    case 'artist':
      artistAlbums();
      break;
    case 'fit':
      go('fit', { plan: 0 });
      learnLengths();
      break;
    case 'measure':
      learnLengths(true);
      break;
    case 'stack':
      go('stack');
      break;
    case 'wheel': {
      const r = find(s.record),
        side = r.marks[s.side],
        i = s.song?.index;
      if (!canUseDial(r)) break;
      const onSide = s.song?.id === r.id && i >= 0 && (!side || (i >= side.from && i < side.to));
      go('cue', { cue: onSide ? i : side?.from || 0 });
      break;
    }
    case 'mark':
      mark(n);
      break;
    case 'needle':
      playRecord(s.record, s.cue);
      break;
    case 'tracks':
      if (s.song?.id) openRecord(s.song.id);
      else {
        say('Waiting for album information');
        poll();
      }
      break;
    case 'retry': {
      const r = find(s.record);
      inspect(r, true).then(() => {
        if (s.view === 'album' && s.record === r.id) repaint();
      });
      render();
      break;
    }
    case 'turn':
      jump(n);
      break;
    case 'group':
      if (historyStack.at(-1)?.view === 'shelf') historyStack.pop();
      s.group = val;
      s.index = 0;
      s.page = 0;
      s.view = 'shelf';
      render();
      break;
    case 'surprise':
      if (!rack().length) {
        say('No records on this shelf');
        break;
      }
      if (historyStack.at(-1)?.view === 'shelf') historyStack.pop();
      s.index = mod(
        s.index + 1 + Math.floor(Math.random() * Math.max(1, rack().length - 1)),
        rack().length
      );
      s.view = 'shelf';
      render();
      break;
    case 'grid':
      go('grid', { page: Math.floor(s.index / 6) });
      break;
    case 'page':
      if (!rack().length) break;
      pageDirection = n < 0 ? -1 : 1;
      s.page = mod(s.page + n, Math.ceil(rack().length / 6));
      render();
      break;
    case 'search':
      checkLibrary();
      go('search', { query: '', numeric: false });
      break;
    case 'key':
      changeQuery(s.query + command.slice(4));
      break;
    case 'numbers':
      s.numeric = !s.numeric;
      render();
      break;
    case 'erase':
      changeQuery(s.query.slice(0, -1));
      break;
    case 'clear':
      changeQuery('');
      break;
    case 'space':
      changeQuery(s.query + ' ');
      break;
    case 'results':
      if (resultMatches().length) go('results', { chunk: 0 });
      else say('No results. Try another title.');
      break;
    case 'detail':
      openRecord(val);
      break;
    case 'side':
      s.side = n;
      render();
      break;
    case 'play':
      playRecord(val, extra == null ? null : Number(extra));
      break;
    case 'cue':
      playRecord(s.record, n);
      break;
    case 'mins':
      s.minutes = clamp(s.minutes + n, 15, 90);
      s.plan = 0;
      render();
      break;
    case 'num':
      s.num = n;
      s.plan = 0;
      render();
      break;

    case 'option':
      s.plan = mod(s.plan + n, choices().length || 1);
      render();
      break;
    case 'addplan': {
      const list = choices(),
        option = list[mod(s.plan, list.length || 1)];
      if (option) addToStack(option.ids);
      break;
    }
    case 'add':
      addToStack([val]);
      break;
    case 'move':
    case 'lower': {
      const dest = n + (key === 'move' ? -1 : 1);
      if (dest >= 0 && dest < s.stack.length) [s.stack[n], s.stack[dest]] = [s.stack[dest], s.stack[n]];
      s.problem = '';
      render();
      break;
    }
    case 'remove':
      s.stack = s.stack.filter((item) => item !== val);
      s.problem = '';
      render();
      break;
    case 'confirm':
      queueFirst();
      break;

    case 'level':
      updateLevel(val, s[val] + Number(extra), true, true);
      break;
    case 'finish':
      setting({ finish: val });
      break;
    case 'motion':
      setting({ speed: val });
      break;
  }
}
let ignoreClick = false,
  pressTimer;
function releaseTouches() {
  clearTimeout(pressTimer);
  touch = null;
  held = false;
}
function events() {
  const activePointers = new Set();
  panel.addEventListener('click', (e) => {
    const button = e.target.closest('button[data-do]');
    if (!button || !panel.contains(button)) return;
    if (e.detail && ignoreClick) {
      e.preventDefault();
      return;
    }
    handle(button.dataset.do);
  });
  panel.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || locking) return;
    if (e.target.closest('[aria-disabled=true]')) return;
    lastActivity = performance.now();
    activePointers.add(e.pointerId);
    ignoreClick = false;
    arm();
    if (activePointers.size > 1 || !e.isPrimary) {
      if (touch?.mode === 'level') {
        s[touch.k] = touch.initial;
        paintLevels();
      }
      ignoreClick = true;
      releaseTouches();
      if (s.view === 'shelf') layFan(0, true);
      return;
    }
    const el = e.target,
      bar = el.closest('[data-level]'),
      fan = el.closest('.fan');
    const mode = el.closest('.source-brand')
      ? 'normal'
      : el.closest('.wheel')
        ? 'wheel'
        : bar
          ? 'level'
          : el.closest('#seek')
            ? 'seek'
            : fan
              ? 'fan'
              : s.view === 'listen'
                ? 'cover'
                : el.closest('.budget div')
                  ? 'minutes'
                  : el.closest('.scroll')
                    ? 'pan'
                    : 'normal';
    const k = bar?.dataset.level;
    touch = {
      id: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      mode,
      k,
      scale: frame.getBoundingClientRect().width / 1080,
      initial: k ? s[k] : s.minutes,
      w: bar?.getBoundingClientRect().width || 1,
      moved: false,
    };
    if (mode === 'wheel') dialAt(e.clientX, e.clientY);
    if (mode === 'cover' && !el.closest('.source-brand'))
      pressTimer = setTimeout(() => {
        if (touch?.mode !== 'cover' || touch.moved || s.view !== 'listen') return;
        ignoreClick = true;
        touch.mode = 'normal';
        if (s.song?.id) openRecord(s.song.id, true);
        else handle('tracks');
      }, 480);
    if (bar) bar.setPointerCapture(e.pointerId);
    if (mode === 'seek') held = true;
  });
  window.addEventListener('pointermove', (e) => {
    if (!touch || e.pointerId !== touch.id) return;
    const t = touch,
      dx = (e.clientX - t.x) / t.scale,
      dy = (e.clientY - t.y) / t.scale;
    if (!t.moved && Math.hypot(dx, dy) > 12) {
      t.moved = true;
      ignoreClick = true;
      t.axis =
        Math.abs(dx) > Math.abs(dy) * 1.35 ? 'x' : Math.abs(dy) > Math.abs(dx) * 1.35 ? 'y' : 'other';
    }
    if (t.moved && t.mode === 'wheel' && s.view === 'cue') dialAt(e.clientX, e.clientY);
    if (!t.moved || t.axis !== 'x') return;
    if (t.mode === 'fan') layFan(clamp(dx / 310, -1, 1));
    if (t.mode === 'level') updateLevel(t.k, t.initial + (100 * (e.clientX - t.x)) / t.w);
    if (t.mode === 'minutes') {
      const m = clamp(t.initial + 5 * Math.round(dx / 40), 15, 90);
      if (m !== s.minutes) {
        s.minutes = m;
        s.plan = 0;
        render();
      }
    }
  });
  const lift = (e) => {
    activePointers.delete(e.pointerId);
    if (!touch || e.pointerId !== touch.id) return;
    const t = touch,
      dx = (e.clientX - t.x) / t.scale,
      dy = (e.clientY - t.y) / t.scale;
    releaseTouches();
    arm();
    if (e.type === 'pointercancel') {
      ignoreClick = true;
      if (t.mode === 'level') {
        s[t.k] = t.initial;
        paintLevels();
      }
      if (t.mode === 'fan') layFan(0, true);
      return;
    }
    if (t.mode === 'level' && t.moved && t.axis === 'x' && s[t.k] !== t.initial)
      updateLevel(t.k, s[t.k], true);
    if (!t.moved) return;
    if (t.mode === 'fan' && s.view === 'shelf' && rack().length) {
      if (t.axis === 'x' && Math.abs(dx) > 65) {
        const step = dx < 0 ? 1 : -1;
        s.index = mod(s.index + step, rack().length);
        render(step + clamp(dx / 310, -1, 1));
      } else layFan(0, true);
    } else if (t.mode === 'cover' && s.view === 'listen') {
      if (t.axis === 'y' && dy < -95) handle('browse');
      else if (t.axis === 'x' && Math.abs(dx) > 130) transport(dx > 0 ? 'prev' : 'next');
    } else if (t.mode === 'normal' && t.axis === 'x' && Math.abs(dx) > 100 && s.view === 'grid')
      handle('page:' + (dx < 0 ? 1 : -1));
  };
  window.addEventListener('pointerup', lift);
  window.addEventListener('pointercancel', lift);
  window.addEventListener('blur', () => {
    releaseTouches();
    activePointers.clear();
    ignoreClick = true;
    arm();
  });
  panel.addEventListener('change', (e) => {
    if (e.target.id === 'seek') seekTo(Number(e.target.value));
  });
  panel.addEventListener('input', (e) => {
    if (e.target.id === 'seek') {
      if (!s.offline) s.pos = Number(e.target.value);
      progressAt = performance.now();
      now();
      arm();
    }
  });
  window.addEventListener('keydown', (e) => {
    const k = e.key;
    lastActivity = performance.now();
    if (locking || e.ctrlKey || e.metaKey || e.altKey) return;
    if (s.view === 'standby' && (k === ' ' || k === 'Enter') && !e.target.closest('button')) {
      e.preventDefault();
      handle('wake');
      return;
    }
    if (k === 'Escape') {
      if (s.view === 'listen') handle('deck');
      else if (s.view === 'deck') handle('listen');
      else back();
      e.preventDefault();
      return;
    }
    if (s.view === 'search') {
      if (k === 'Backspace') handle('erase');
      else if (k === 'Enter' && !e.target.closest('button')) handle('results');
      else if (k.length === 1 && !(k === ' ' && e.target.closest('button'))) changeQuery(s.query + k);
      else return;
      e.preventDefault();
      return;
    }
    if (e.target.id === 'seek') return;
    const level = e.target.dataset.level;
    if (level && ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(k)) {
      updateLevel(
        level,
        s[level] + (['ArrowLeft', 'ArrowDown'].includes(k) ? -1 : 1) * (level === 'volume' ? 5 : 10),
        true,
        true
      );
    } else if (k === ' ' && !e.target.closest('button')) transport('toggle');
    else if (k === 'ArrowRight' || k === 'ArrowLeft') {
      const dir = k === 'ArrowRight' ? 1 : -1;
      if (s.view === 'cue') mark(mod(s.cue + dir, find(s.record).tracks.length));
      else if (s.view === 'shelf') jump(dir);
      else if (s.view === 'grid') handle('page:' + dir);
      else if (s.view === 'fit') handle('mins:' + dir * 5);
      else if (s.view === 'listen' || s.view === 'deck') transport(dir === 1 ? 'next' : 'prev');
      else return;
    } else if (k.toLowerCase() === 'm') go('menu');
    else return;
    e.preventDefault();
  });
}
function mark(index) {
  if (s.view !== 'cue') return;
  const r = find(s.record);
  const i = Number.isInteger(index) ? clamp(index, 0, r.tracks.length - 1) : 0;
  const [name, d] = r.tracks[i];
  s.cue = i;
  $$('.wheel [data-band]').forEach((el) =>
    el.classList.toggle('selected', Number(el.dataset.band) === i)
  );
  $$('.track-index').forEach((el, j) => {
    el.classList.toggle('selected', i === j);
    el.setAttribute('aria-pressed', String(i === j));
  });
  $('#cue-name').textContent = name;
  $('#cue-meta').textContent = r.artist + ' · ' + time(d);
  $('.cue-play span').textContent = 'Play from ' + stepNumber(r, i);
  $('.cue-play').setAttribute('aria-label', 'Play from ' + stepNumber(r, i) + ' · ' + name);
  fitText();
}
function dialAt(x, y) {
  const b = frame.getBoundingClientRect(),
    factor = 1080 / b.width;
  const dx = (x - b.left) * factor - 540,
    dy = (y - b.top) * factor - 540;
  if (Math.hypot(dx, dy) < 340 || Math.hypot(dx, dy) > 555) return;
  const r = find(s.record);
  const at = mod(Math.atan2(dx, -dy) / (2 * Math.PI), 1) * r.duration;
  let total = 0;
  const i = r.tracks.findIndex((t) => (total += t[1]) > at);
  if (i >= 0 && s.cue !== i) mark(i);
}

window.addEventListener(
  'error',
  (event) => {
    if (event.target instanceof HTMLImageElement) {
      const img = event.target;
      const cell = img.closest('.matrix .cell');
      if (cell && s.view === 'grid' && panel.contains(cell)) {
        const record = find(cell.dataset.do?.split(':')[1]);
        if (record?.gridImage && record.image && img.getAttribute('src') === record.gridImage &&
            record.image !== record.gridImage) {
          record.gridImage = '';
          img.src = record.image;
          return;
        }
      }
      img.remove();
      return;
    }
  },
  true
);
panel.addEventListener('contextmenu', (e) => e.preventDefault());
window.addEventListener('resize', fitWindow);
window.addEventListener('offline', clearGridWarmup);
window.addEventListener('online', prepareNextGrid);
// Throughput estimates can change on each download. Cancel on a downgrade,
// but never restart a prefetch just because the connection estimate moved.
navigator.connection?.addEventListener?.('change', () => {
  if (!mayPrepareGrid()) clearGridWarmup();
});
document.addEventListener('visibilitychange', () => {
  prepareNextGrid();
  motor();
  if (!document.hidden) poll();
});
reduced.addEventListener('change', () => (s.view === 'display' ? render() : motor()));
fitWindow();
events();
render();
document.fonts.ready.then(() => {
  fitText();
  fitWindow();
});
poll().then(() => {
  const entry = new URLSearchParams(location.search).get('view');
  if (entry === 'records') handle('browse');
  if (entry === 'controls') handle('room');
  readLight();
  if (s.epoch && !s.offline) checkLibrary();
});
listenForChanges();
root.classList.add('ready');
clearTimeout(window.bootTimer);
