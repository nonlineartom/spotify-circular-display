// Runs in the radio's own Chromium only. Suno's page does the playing; this
// draws a round screen over it and presses Suno's own playbar buttons.
(() => {
  "use strict";
  const extensionPage = location.protocol === "chrome-extension:";
  const onSuno = location.hostname === "suno.com";
  const PLAYLIST = /^\/playlist\/[0-9a-f-]{36}\/?$/;
  const CHOOSER = "/me/playlists";

  // The launcher passes the volume in the fragment. The tab's session storage
  // remembers the station while a sign-in visits other Suno pages.
  const store = onSuno ? sessionStorage : null;
  const launch = new URLSearchParams(location.hash.slice(1));
  if (onSuno && launch.has("radio-volume") && PLAYLIST.test(location.pathname)) {
    store.setItem("radio-station", location.pathname);
    store.setItem("radio-volume", launch.get("radio-volume"));
    store.setItem("radio-port", launch.get("radio-port"));
  }
  const station = store && store.getItem("radio-station");
  const onAir = Boolean(station) && location.pathname === station;
  const signedIn = () => /(?:^|;\s*)__client_uat[^=;]*=[1-9]/.test(document.cookie);

  const ICONS = {
    close: '<path d="M6 6l12 12M6 18L18 6"/>',
    prev: '<path fill="currentColor" d="M18 5 7 12l11 7z"/><path d="M5 5v14" stroke-width="2.4"/>',
    next: '<path fill="currentColor" d="m6 5 11 7-11 7z"/><path d="M19 5v14" stroke-width="2.4"/>',
    play: '<path fill="currentColor" d="M6.5 4.5v15l13-7.5z"/>',
    pause: '<path fill="currentColor" stroke="none" d="M5.5 4h4.6v16H5.5zM14 4h4.6v16H14z"/>',
    love: '<path d="M12 20.5S3.5 15.4 3.5 9.3A4.6 4.6 0 0 1 12 6.8a4.6 4.6 0 0 1 8.5 2.5c0 6.1-8.5 11.2-8.5 11.2z"/>',
    ehhh: '<circle cx="12" cy="12" r="9"/><path d="M8.5 9.5v.01M15.5 9.5v.01" stroke-width="2.6"/><path d="M8 15.5c1.4-1.3 2.6-1.3 4 0s2.6 1.3 4 0"/>',
  };
  const icon = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

  const CSS = `
    :host { all:initial; }
    * { box-sizing:border-box; margin:0; }
    [hidden] { display:none !important; }
    #screen { position:fixed; inset:0; z-index:2147483646; overflow:hidden; background:#07060d; color:#faf6ee;
      font:500 24px/1.3 Montserrat,sans-serif; user-select:none; -webkit-tap-highlight-color:transparent; }
    #glow { position:absolute; inset:-90px; background:
      radial-gradient(circle at 30% 25%,#5b2a86aa,transparent 55%),radial-gradient(circle at 72% 78%,#1c7a5caa,transparent 55%),#0b0914; }
    #glow img { width:100%; height:100%; object-fit:cover; filter:blur(48px) brightness(.42) saturate(1.3); }
    svg { display:block; width:50%; height:50%; fill:none; stroke:currentColor; stroke-width:1.75;
      stroke-linecap:round; stroke-linejoin:round; pointer-events:none; }
    button { display:grid; place-items:center; padding:0; border:0; border-radius:99px; color:inherit;
      background:none; font:inherit; cursor:pointer; touch-action:manipulation; }
    button:active { opacity:.65; }
    button:focus-visible { outline:3px solid #e9bf84; outline-offset:3px; }
    #exit { position:fixed; z-index:2147483647; left:764px; top:124px; width:72px; height:72px;
      color:#faf6ee; background:#1b1a22e6; border:1px solid #ffffff55; }
    #ring { position:absolute; inset:0; width:1080px; height:1080px; stroke-width:7; }
    #ring circle:first-child { stroke:#ffffff1f; }
    #ring circle:last-child { stroke:#e9bf84; transform:rotate(-90deg); transform-origin:50% 50%; }
    h1 { position:absolute; left:244px; top:124px; width:500px; height:72px; display:flex; align-items:center;
      font-size:33px; font-weight:600; letter-spacing:-.02em; }
    #art { position:absolute; left:360px; top:226px; width:360px; height:360px; border-radius:22px;
      object-fit:cover; box-shadow:0 18px 50px #000a; }
    #copy { position:absolute; left:150px; top:612px; width:780px; text-align:center; }
    #title { font-size:42px; font-weight:600; line-height:1.15; letter-spacing:-.03em; white-space:nowrap;
      overflow:hidden; text-overflow:ellipsis; }
    #note { margin-top:8px; color:#d0ccc6; }
    #transport { position:absolute; left:290px; top:722px; width:500px; display:flex; align-items:center; justify-content:space-between; }
    #transport button { width:104px; height:104px; }
    #transport #toggle { width:124px; height:124px; color:#241e15; background:#e9bf84; }
    .rate { position:absolute; top:331px; width:150px; height:150px; align-content:center; gap:8px; border-radius:36px;
      font-size:22px; font-weight:600; white-space:nowrap; }
    .rate svg { width:62px; height:62px; }
    .rate[aria-pressed="true"] { color:#241e15; background:#e9bf84; }
    #love { left:180px; }
    #ehhh { left:750px; }
    #volume { position:absolute; left:360px; top:862px; width:360px; display:flex; align-items:center; justify-content:space-between; }
    #volume button { width:80px; height:72px; font-size:38px; }
    .pill { min-height:68px; padding:0 34px; border:1px solid #ffffff55; background:#1b1a22e6; color:#faf6ee; font-weight:600; }
    #list { position:absolute; left:190px; top:222px; width:700px; height:650px; overflow-y:auto; touch-action:pan-y;
      scrollbar-width:none; }
    #list button { display:flex; align-items:center; gap:26px; width:100%; min-height:112px; padding:12px 22px;
      border-radius:22px; text-align:left; font-size:28px; font-weight:600; }
    #list button[aria-current] { background:#e9bf8426; color:#f3d3a4; }
    #list img, #list i { flex:none; width:88px; height:88px; border-radius:12px; object-fit:cover; background:#ffffff1a; }
    #list span { overflow:hidden; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; }
    :is(#sign-in,#change) { position:absolute; left:50%; top:946px; transform:translateX(-50%); min-height:60px; font-size:21px; white-space:nowrap; }
    #retry { position:absolute; left:50%; top:760px; transform:translateX(-50%); }
    #back { position:fixed; z-index:2147483647; left:244px; top:128px; color:#faf6ee; font:600 22px Montserrat,sans-serif; }
    #screen.waiting #copy { top:470px; }
    #screen.waiting :is(#art,.rate,#transport,#volume,#ring) { display:none; }
  `;

  const host = document.createElement("div");
  const root = host.attachShadow({ mode: "closed" });
  // Constructed sheets are not subject to the page's style policy.
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(CSS);
  root.adoptedStyleSheets = [sheet];
  const RADIUS = 533, LENGTH = 2 * Math.PI * RADIUS;
  root.innerHTML = `
    <div id="screen" class="waiting" hidden>
      <div id="glow"><img alt="" hidden></div>
      <svg id="ring" viewBox="0 0 1080 1080" aria-hidden="true">
        <circle cx="540" cy="540" r="${RADIUS}"/>
        <circle cx="540" cy="540" r="${RADIUS}" stroke-dasharray="${LENGTH}" stroke-dashoffset="${LENGTH}"/>
      </svg>
      <h1>Interdimensional Radio</h1>
      <img id="art" alt="">
      <button id="love" class="rate" aria-pressed="false">${icon("love")}<span>Love</span></button>
      <button id="ehhh" class="rate" aria-pressed="false">${icon("ehhh")}<span>Ehhh</span></button>
      <div id="copy" role="status"><p id="title">Tuning in…</p><p id="note"></p></div>
      <div id="transport">
        <button id="prev" aria-label="Previous song">${icon("prev")}</button>
        <button id="toggle" aria-label="Pause">${icon("pause")}</button>
        <button id="next" aria-label="Next song">${icon("next")}</button>
      </div>
      <div id="volume">
        <button id="quieter" aria-label="Quieter">−</button><span id="level"></span><button id="louder" aria-label="Louder">+</button>
      </div>
      <button id="retry" class="pill" hidden>Try again</button>
      <button id="sign-in" class="pill" hidden>Sign in to Suno</button>
      <button id="change" class="pill" hidden>Change playlist</button>
      <div id="list" hidden></div>
    </div>
    <button id="back" class="pill" hidden>Back to the radio</button>
    <button id="exit" aria-label="Leave Interdimensional Radio">${icon("close")}</button>`;
  const $ = (id) => root.getElementById(id);
  const setText = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  // Suno's React app may discard nodes it does not know, so keep checking.
  const attach = () => { if (!host.isConnected) document.documentElement.append(host); };
  attach();
  $("exit").addEventListener("click", () => chrome.runtime.sendMessage("exit"));

  if (extensionPage) {
    $("screen").hidden = false;
    setText("title", "No signal");
    setText("note", "Suno can’t be reached. Check the Wi-Fi.");
    $("retry").hidden = false;
    $("retry").addEventListener("click", () => location.replace(decodeURIComponent(location.hash.slice(1))));
    return;
  }

  // Suno's own list of the person's playlists, redrawn for the round screen.
  function choosePlaylist() {
    $("screen").hidden = false;
    root.querySelector("h1").hidden = true;
    setText("title", "Finding your playlists…");
    const opened = Date.now();
    let drawn = "", saving = false;
    function choose(path) {
      if (saving) return;
      saving = true;
      $("list").hidden = true;
      setText("title", "Tuning in…");
      setText("note", "");
      chrome.runtime.sendMessage({ playlist: `https://suno.com${path}`, port: store.getItem("radio-port") }, (saved) => {
        if (chrome.runtime.lastError || !saved) {
          saving = false;
          $("list").hidden = false;
          setText("title", "");
          $("back").textContent = "Not saved. Go back";
          return;
        }
        store.setItem("radio-station", path);
        location.assign(path);
      });
    }
    setInterval(() => {
      attach();
      const found = new Map();
      for (const link of document.querySelectorAll('a[href*="/playlist/"]')) {
        const path = link.pathname.replace(/\/$/, "");
        if (!PLAYLIST.test(path)) continue;
        const entry = found.get(path) || { name: "", image: "" };
        entry.name = entry.name || link.textContent.trim();
        const image = link.querySelector("img");
        entry.image = entry.image || (image ? image.src : "");
        found.set(path, entry);
      }
      for (const [path, entry] of found) if (!entry.name) found.delete(path);
      if (!found.size) {
        if (Date.now() - opened > 30000) setText("title", "No playlists found");
        return;
      }
      const key = JSON.stringify([...found]);
      if (key === drawn || saving) return;
      drawn = key;
      setText("title", "");
      $("list").replaceChildren(...[...found].map(([path, { name, image }]) => {
        const button = document.createElement("button");
        const art = document.createElement(image ? "img" : "i");
        const label = document.createElement("span");
        if (image) { art.src = image; art.alt = ""; }
        label.textContent = name;
        button.append(art, label);
        if (path === station) button.setAttribute("aria-current", "true");
        button.addEventListener("click", () => choose(path));
        return button;
      }));
      $("list").hidden = false;
    }, 500);
  }

  if (!onAir) {
    // Sign-in and anything else: the page itself, plus the way out.
    if (station) {
      $("back").hidden = false;
      $("back").addEventListener("click", () => location.assign(station));
    }
    if (station && location.pathname === CHOOSER) return choosePlaylist();
    const wasSignedIn = signedIn();
    setInterval(() => {
      attach();
      if (station && !wasSignedIn && signedIn()) location.assign(station);
    }, 1000);
    return;
  }

  // ── On air ──
  const cover = new CSSStyleSheet();
  cover.replaceSync("body { visibility:hidden !important; }");
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, cover];
  $("screen").hidden = false;

  const audio = () => document.getElementById("active-audio-play");
  const playbar = (name) => document.querySelector(`button[aria-label="Playbar: ${name} button"]`);
  const songId = (link) => link && (link.getAttribute("href").match(/\/song\/([0-9a-f-]{36})/) || [])[1];
  const songs = new Set();
  let wanted = true;       // false only after a person presses pause
  let quietSince = Date.now(), lastPress = 0, lastTime = 0, heard = false, shownArt = "";

  let volume = Math.min(100, Math.max(0, Number(store.getItem("radio-volume")) || 0));
  function applyVolume() {
    const level = (volume / 100) ** 2;  // closer to how loudness is heard
    const player = audio();
    if (player && Math.abs(player.volume - level) > 0.001) player.volume = level;
    setText("level", `${volume}%`);
  }
  function stepVolume(step) {
    volume = Math.min(100, Math.max(0, volume + step));
    store.setItem("radio-volume", volume);
    applyVolume();
  }

  // Suno lists 50 songs until the page is scrolled, and its Play button queues
  // only the songs listed, then moves on to other people's. Reach the end first.
  let listed = 0, grewAt = Date.now(), complete = false;
  function loadWholeList() {
    const rows = document.querySelectorAll('a[href*="/song/"]:not([aria-label^="Playbar"])');
    if (songs.size > listed) { listed = songs.size; grewAt = Date.now(); quietSince = Date.now(); }
    if (!rows.length) return;
    const count = [...document.querySelectorAll("span,div,p")]
      .map((node) => !node.children.length && /^\D{0,3}([\d,]+) songs?$/.exec(node.textContent.trim())).find(Boolean);
    const total = count ? Number(count[1].replace(/,/g, "")) : Infinity;
    // Removed songs can leave the list short of its count, so do not wait for ever.
    if (songs.size >= total || Date.now() - grewAt > (total === Infinity ? 5000 : 15000)) { complete = true; return; }
    let box = rows[rows.length - 1].parentElement;
    while (box && !(box.scrollHeight > box.clientHeight && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
    box = box || document.scrollingElement;
    // Step back first: a list already at its end does not report a scroll.
    box.scrollTop = box.scrollHeight - box.clientHeight - 200;
    box.scrollTop = box.scrollHeight;
  }

  function startPlaylist() {
    const button = [...document.querySelectorAll('button[aria-label="Play playlist"]')].find((b) => b.offsetWidth);
    if (button) button.click();
  }

  function showArt(source) {
    if (!source || source === shownArt) return;
    shownArt = source;
    const art = $("art"), glow = $("glow").firstElementChild;
    art.onerror = () => { art.onerror = null; art.src = source; };
    art.src = source.replace("/image_", "/image_large_");
    glow.src = source;
    glow.hidden = false;
  }

  // Ratings are kept by the display's server, to steer the next playlist.
  const titleLink = () => document.querySelector('a[aria-label^="Playbar: Title for "]');
  const titleText = (link) => link ? link.getAttribute("aria-label").replace("Playbar: Title for ", "") : "";
  const LABELS = { love: "Love", ehhh: "Ehhh" };
  let ratings = {}, rating = false;
  chrome.runtime.sendMessage({ ratings: true, port: store.getItem("radio-port") }, (saved) => {
    if (!chrome.runtime.lastError && saved) ratings = { ...saved, ...ratings };
  });
  function showRating() {
    const mine = ratings[songId(titleLink())];
    for (const name of Object.keys(LABELS)) {
      const pressed = String(mine === name);
      if ($(name).getAttribute("aria-pressed") !== pressed) $(name).setAttribute("aria-pressed", pressed);
    }
  }
  function rate(name) {
    const link = titleLink(), song = songId(link);
    if (!song || rating) return;
    rating = true;
    const before = ratings[song];
    ratings[song] = before === name ? null : name;  // a second tap takes it back
    showRating();
    const message = { rate: { song, title: titleText(link), rating: ratings[song] }, port: store.getItem("radio-port") };
    chrome.runtime.sendMessage(message, (saved) => {
      rating = false;
      if (!chrome.runtime.lastError && saved) return;
      ratings[song] = before;
      showRating();
      const label = $(name).querySelector("span");
      label.textContent = "Not saved";
      setTimeout(() => { label.textContent = LABELS[name]; }, 3000);
    });
  }

  function tick() {
    attach();
    applyVolume();
    const player = audio();
    const started = Boolean(player && player.src && !player.paused && !player.ended);
    // A song that has started but is not moving is silent: the sound output is
    // busy, or the network has stalled.
    const playing = started && player.currentTime !== lastTime;
    lastTime = player ? player.currentTime : 0;
    for (const link of document.querySelectorAll('a[href*="/song/"]:not([aria-label^="Playbar"])')) songs.add(songId(link));
    if (!complete) loadWholeList();
    const title = titleLink();
    const current = songId(title);

    if (playing) { heard = true; quietSince = Date.now(); }
    // Suno can carry on into other people's songs, or stop, after the last one.
    const strayed = playing && current && songs.size > 0 && !songs.has(current);
    const silent = wanted && !playing && Date.now() - quietSince > (heard ? 6000 : 0);
    if (complete && (strayed || silent) && Date.now() - lastPress > 5000) {
      lastPress = Date.now();
      const resume = heard && !strayed && player && player.currentTime > 0 && !player.ended && playbar("Play");
      if (resume && !resume.disabled) resume.click();
      else startPlaylist();
    }

    const lost = wanted && !playing && Date.now() - quietSince > 45000;
    $("screen").classList.toggle("waiting", !heard || lost);
    $("retry").hidden = !lost;
    $("sign-in").hidden = signedIn();
    $("change").hidden = !signedIn();
    if (lost) {
      setText("title", "No signal");
      setText("note", "Suno isn’t playing.");
    } else if (heard) {
      setText("title", titleText(title));
      setText("note", document.title.split(" by @")[0]);
      const image = title && document.querySelector(`img[src*="${current}"]`);
      showArt(image ? image.src.split("?")[0] : "");
    }
    showRating();
    const action = started ? "Pause" : "Play";
    if ($("toggle").getAttribute("aria-label") !== action) {
      $("toggle").setAttribute("aria-label", action);
      $("toggle").innerHTML = icon(action.toLowerCase());
    }
    const share = player && player.duration > 0 ? Math.min(1, player.currentTime / player.duration) : 0;
    $("ring").lastElementChild.style.strokeDashoffset = LENGTH * (1 - share);
  }

  $("toggle").addEventListener("click", () => {
    const pause = playbar("Pause");
    wanted = !pause;
    quietSince = Date.now();
    const button = pause || playbar("Play");
    if (button) button.click();
    setTimeout(tick, 150);
  });
  for (const [id, name] of [["prev", "Previous Song"], ["next", "Next Song"]]) {
    $(id).addEventListener("click", () => {
      wanted = true;
      quietSince = Date.now();
      const button = playbar(name);
      if (button) button.click();
    });
  }
  for (const name of Object.keys(LABELS)) $(name).addEventListener("click", () => rate(name));
  $("quieter").addEventListener("click", () => stepVolume(-5));
  $("louder").addEventListener("click", () => stepVolume(5));
  $("retry").addEventListener("click", () => location.reload());
  $("sign-in").addEventListener("click", () => location.assign("/sign-in"));
  $("change").addEventListener("click", () => location.assign(CHOOSER));
  // Suno sets its own volume when a song loads; correct it before it is heard.
  for (const event of ["volumechange", "loadedmetadata", "play"]) document.addEventListener(event, applyVolume, true);
  setInterval(tick, 500);
})();
