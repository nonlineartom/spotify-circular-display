'use strict';
(() => {
  const el = (id) => document.getElementById(id);
  const main = document.querySelector('main');
  const onGlass = document.documentElement.classList.contains('panel');
  const key = createTouchKeyboard({ element: el('keys'), onDone: close });
  const status = (copy) => {
    el('status').textContent = copy;
  };
  const format = (ms) =>
    Math.floor(ms / 60000) + ':' + String(Math.floor(ms / 1000) % 60).padStart(2, '0');
  let albums = [],
    serial = 0,
    epoch = '',
    scope = '',
    record = null,
    lastTouch = Date.now();
  const select = el('collection'),
    split = el('side'),
    form = el('pressing');
  function close() {
    key.close();
    main.classList.remove('editing');
    if (document.activeElement?.matches('input,textarea')) document.activeElement.blur();
  }
  function clear(text, login = false) {
    close();
    epoch = '';
    serial++;
    record = null;
    albums = [];
    el('fields').hidden = true;
    form.hidden = true;
    form.reset();
    el('artist').textContent = '';
    el('title').textContent = '';
    el('sleeve').removeAttribute('src');
    el('listen').removeAttribute('href');
    select.replaceChildren();
    split.replaceChildren();
    el('unlock').hidden = !login;
    el('again').hidden = false;
    status(text);
  }
  async function read(path, body = null) {
    const r = await fetch(path, {
      cache: 'no-store',
      signal: AbortSignal.timeout(17500),
      redirect: 'error',
      ...(body
        ? {
            method: 'POST',
            body: JSON.stringify(body),
            headers: { 'Content-Type': 'application/json' },
          }
        : {}),
    });
    const data = await r.json();
    if (r.status === 401) {
      clear('Unlock owner settings, then open Vinyl shelf & side marks.', true);
      return;
    }
    if (
      data.code === 'profile_changed' ||
      (epoch && data.profile_epoch && data.profile_epoch !== epoch)
    ) {
      clear('Listener changed. Refresh the shelf.');
      return;
    }
    if (!r.ok) throw Error(data.error || 'Could not complete that request.');
    return data;
  }
  function updateTime() {
    if (!record) return;
    const n = Number(split.value);
    const durations = record.tracks.map((t) => t.duration_ms);
    const a = durations.slice(0, n).reduce((a, b) => a + b, 0),
      total = durations.reduce((a, b) => a + b, 0);
    el('length').style.width = (n && total ? (100 * a) / total : 0) + '%';
    el('timing').textContent = durations.every((d) => Number.isInteger(d) && d > 0)
      ? n
        ? 'Side A  ' + format(a) + '   /   Side B  ' + format(total - a)
        : 'Digital order · ' + format(total)
      : 'Timing unavailable';
    el('earlier').disabled = n === 0;
    el('later').disabled = n + 1 >= durations.length;
  }
  async function choose() {
    close();
    const seq = ++serial;
    const selected = albums.find((a) => a.uri === select.value);
    record = null;
    form.hidden = true;
    el('again').hidden = true;
    el('fields').scrollTop = 0;
    if (!selected) {
      status('Choose a record to edit.');
      return;
    }
    status('Reading the running order…');
    try {
      const data = await read(
        '/api/library/item?' +
          new URLSearchParams({ uri: selected.uri, profile_epoch: epoch, pressing: '1' })
      );
      if (seq !== serial || !data) return;
      const p = data.pressing;
      if (!p?.order || !data.tracks.length) throw Error('No verified running order. Try again later.');
      record = data;
      el('title').textContent = selected.title;
      el('artist').textContent = selected.subtitle;
      if (/^https:\/\/i\.scdn\.co\/image\/|^\/static\//.test(selected.image || ''))
        el('sleeve').src = selected.image;
      else el('sleeve').removeAttribute('src');
      el('listen').href = 'https://open.spotify.com/album/' + selected.uri.split(':')[2];
      el('listen').onclick = onGlass
        ? (e) => {
            e.preventDefault();
            status('Open Spotify from the record on the player.');
          }
        : null;
      el('shelf').value = p.shelf || '';
      el('note').value = p.note || '';
      split.replaceChildren(
        new Option('No side break', '0'),
        ...data.tracks
          .slice(1)
          .map((t, i) => new Option(String(i + 2).padStart(2, '0') + ' · ' + t.name, i + 1))
      );
      split.value = String(p.side_b || 0);
      form.hidden = false;
      updateTime();
      status(p.changed ? 'Track order changed. Choose side B again.' : '');
    } catch (e) {
      if (seq === serial) {
        status(e.message);
        el('again').hidden = false;
      }
    }
  }
  async function open() {
    clear('Checking your vinyl shelf…');
    el('again').hidden = true;
    const seq = serial;
    try {
      const c = await read('/api/crate');
      if (!c || seq !== serial) return;
      epoch = c.profile_epoch;
      scope = c.profile_state;
      albums = c.sections.find((s) => s.id === 'vinyls')?.items || [];
      if (!albums.length) {
        clear('No shared records loaded. Try again after refreshing the library.');
        return;
      }
      select.replaceChildren(
        new Option('Choose a record', ''),
        ...albums.map((a) => new Option(a.title + ' · ' + a.subtitle, a.uri))
      );
      const requested = new URLSearchParams(location.search).get('record');
      select.value = albums.some((r) => r.uri === requested) ? requested : '';
      el('fields').hidden = false;
      choose();
    } catch {
      if (seq === serial) clear('The library did not respond. Try again.');
    }
  }
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    close();
    if (!record || el('save').disabled) return;
    const seq = serial;
    const values = {
      profile_epoch: epoch,
      uri: select.value,
      order: record.pressing.order,
      revision: record.pressing.revision,
      side_b: Number(split.value),
      shelf: el('shelf').value,
      note: el('note').value,
    };
    const controls = Array.from(document.querySelectorAll('form input,form button,select,textarea'));
    controls.forEach((field) => (field.disabled = true));
    status('Saving…');
    try {
      const result = await read('/api/longplay/pressing', values);
      if (seq !== serial || !result) return;
      const saved = select.value;
      await choose();
      if (saved === select.value && record) status('Saved to the shared shelf.');
    } catch (e) {
      if (seq === serial) {
        status(e.message);
        el('again').hidden = false;
      }
    } finally {
      controls.forEach((field) => (field.disabled = false));
      updateTime();
    }
  });
  for (const id of ['shelf', 'note']) {
    const field = el(id);
    if (onGlass) {
      field.inputMode = 'none';
      field.addEventListener('focus', () => {
        main.classList.add('editing');
        key.open(field);
        field.scrollIntoView({ block: 'center' });
      });
    }
  }
  el('earlier').onclick = () => {
    split.selectedIndex--;
    updateTime();
  };
  el('later').onclick = () => {
    split.selectedIndex++;
    updateTime();
  };
  split.onchange = updateTime;
  select.onchange = choose;
  el('again').onclick = open;
  // The long-lived settings screen must forget the prior listener, too.
  let checking = false;
  setInterval(async () => {
    if (onGlass && Date.now() - lastTouch > 180000) {
      location.replace('/');
      return;
    }
    if (!epoch || checking || document.hidden) return;
    checking = true;
    const seen = serial;
    try {
      const r = await fetch('/api/now-playing', {
        cache: 'no-store',
        signal: AbortSignal.timeout(4200),
      });
      const data = r.status === 204 ? null : await r.json();
      const present = data?.profile_epoch || r.headers.get('X-Spotify-Profile-Epoch');
      const state = data?.profile_state || r.headers.get('X-Spotify-Profile-State');
      if (seen === serial && (present !== epoch || scope !== state))
        clear('Listener changed. Refresh the shelf.');
    } catch {
      if (seen === serial) clear('The receiver is unavailable. Refresh the shelf.');
    } finally {
      checking = false;
    }
  }, 5000);
  ['pointerdown', 'keydown', 'input'].forEach((event) =>
    document.addEventListener(event, () => (lastTouch = Date.now()))
  );
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) open();
  });
  open();
})();
