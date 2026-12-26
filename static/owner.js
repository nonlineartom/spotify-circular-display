/* Owner-only data and one-use links stay in memory. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  // Keep Close reachable on the round screen even while the first owner
  // request is pending or unavailable. This only affects layout.
  if (["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) document.body.classList.add("kiosk");
  const tabs = [...document.querySelectorAll(".section-nav button")];
  const sections = tabs.map(button => button.getAttribute("aria-controls"));
  const params = new URLSearchParams(location.search);
  const from = params.get("from");
  const returnPath = from === "controls" ? "/?view=controls" : from === "library" ? "/?view=records" : "/";
  const initial = location.hash.slice(1) || params.get("section");
  let section = sections.includes(initial) ? initial : "library";
  let page = section;
  let previousFocus = null;
  let overview = null, authorised = false, refreshing = false, refreshTimer;
  let diagnosticState = null, lastHealthCheck = "";
  let pairing = null, pairingBusy = false, pairingTimer;
  let selectedPerson = null;
  let lightingSaved = null, lightingDirty = false, lightingBusy = false, lightingConflict = false;
  let lightingLoadSequence = 0, discoveryTimer, discoverySequence = 0;
  let deviceSequence = 0, lightScroll = 0;
  let editingInput = null, touchKeyboard = null;
  let pendingNavigation = null;
  let coverTimer, coverRequest = 0, coverBusy = false;
  function text(element, value) { element.textContent = value; }
  function message(id, value) {
    text($(id), value || "");
    $(id).hidden = !value;
  }
  function errorMessage(error) {
    return error && error.message ? error.message : "The display could not be reached. Please try again.";
  }
  async function api(path, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(path, {
        credentials: "same-origin", cache: "no-store", ...options,
        headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers },
        signal: controller.signal,
      });
      let data = null;
      if (response.status !== 204) {
        try { data = await response.json(); } catch (_) { /* Handle non-JSON failure responses below. */ }
      }
      if (!response.ok) {
        const error = new Error(data && data.error || `The request failed (${response.status}). Please try again.`);
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The display took too long to respond. Please try again.");
      if (error instanceof TypeError) throw new Error("The display could not be reached. Check your connection and try again.");
      throw error;
    } finally { clearTimeout(timer); }
  }
  function post(path, body = {}) { return api(path, { method: "POST", body: JSON.stringify(body) }); }
  function safeWebURL(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    try {
      const url = new URL(value, location.origin);
      return /^https?:$/.test(url.protocol) && !url.username && !url.password ? url : null;
    } catch (_) { return null; }
  }
  function dateLabel(timestamp) {
    const value = Number(timestamp);
    if (!Number.isFinite(value) || value <= 0) return "";
    const date = new Date(value * 1000);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  }
  function durationLabel(seconds) {
    if (!Number.isFinite(Number(seconds))) return "Unavailable";
    const minutes = Math.floor(Math.max(0, Number(seconds)) / 60);
    if (minutes < 1) return "Just started";
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    return hours < 24 ? `${hours} hr ${minutes % 60} min` : `${Math.floor(hours / 24)} days ${hours % 24} hr`;
  }

  function setLogin(required) {
    authorised = !required;
    $("loading").hidden = true;
    $("owner-login").hidden = !required;
    $("owner-content").hidden = required;
    if (required) {
      stopCoverStatus();
      clearTimeout(refreshTimer);
      cancelDiscovery();
      clearPairing();
      selectedPerson = null;
      $("leave-dialog").close();
      closeInputEditor();
      $("linked-people").replaceChildren();
      delete $("linked-people").dataset.rendered;
      message("account-result", "");
      page = section;
      updateHeader();
    }
  }
  function handleAuth(error) {
    if (error.status !== 401 && error.status !== 403) return false;
    setLogin(true);
    message("login-error", "Unlock owner settings to continue.");
    return true;
  }
  function updateHeader() {
    const nested = authorised && page !== section;
    const titles = {
      "guest-guide": "Guest access", "pairing-panel": pairing?.profile_kind === "guest" ? "Guest access" : "Link library",
      person: "Library", shortcuts: "Touch shortcuts", add: "Add a light", edit: "Light",
    };
    text($("page-title"), nested ? titles[page] : "Settings");
    $("owner-back").hidden = !nested && returnPath === "/";
    $("owner-back").setAttribute("aria-label", nested ? "Back" : from === "library" ? "Back to Library" : "Back to Controls");
    document.querySelector(".section-nav").hidden = nested;
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.getAttribute("aria-controls") === section));
  }
  function show(next, focus = true) {
    const wasNested = page !== section;
    if (page === "health" && next !== page) stopCoverStatus();
    if (page === "pairing-panel" && next !== page) clearPairing();
    if (page === "add" && next !== page) cancelDiscovery();
    if (page === "person" && next !== page) selectedPerson = null;
    if (sections.includes(next)) section = next;
    else if (!wasNested) previousFocus = document.activeElement;
    if (page === "lighting" && (next === "edit" || next === "add")) lightScroll = $("lighting-scroll").scrollTop;
    page = next;
    const shown = page === "edit" || page === "add" ? "lighting" : page;
    for (const panel of document.querySelectorAll("[data-page]")) panel.hidden = panel.id !== shown;
    $("lighting-list").hidden = page !== "lighting";
    $("lighting-devices").hidden = page !== "edit";
    $("lighting-discovery").hidden = page !== "add";
    if (shown === "lighting") $("lighting-scroll").scrollTop = page === "lighting" ? lightScroll : 0;
    if (page !== section && shown !== "lighting") $(page).scrollTop = 0;
    updateHeader();
    if (page === "health") updateCoverStatus();
    if (focus && page !== section) $("page-title").focus({preventScroll:true});
    if (wasNested && page === section && focus) {
      const target = previousFocus?.isConnected && previousFocus.getClientRects().length ? previousFocus : $("page-title");
      target.focus({preventScroll:true});
    }
  }
  function navigate(action) {
    if (lightingBusy) return;
    if (!lightingDirty) return action();
    pendingNavigation = action;
    $("leave-save").disabled = lightingConflict;
    $("leave-dialog").showModal();
  }
  function back() {
    if (lightingBusy) return;
    if (page === "pairing-panel" && pairing?.returnPerson) showPerson(pairing.returnPerson);
    else if (page !== section) show(section);
    else navigate(() => location.assign(returnPath));
  }
  $("owner-back").addEventListener("click", back);
  $("owner-close").addEventListener("click", event => {
    event.preventDefault();
    navigate(() => location.assign("/"));
  });
  function selectSection(next) {
    if (!sections.includes(next) || next === section) return;
    navigate(() => {
      history.replaceState(null, "", "#" + next);
      show(next);
      if (next === "lighting" && lightingSaved) loadLighting();
      if (next !== "lighting") refreshOverview();
    });
  }
  for (const tab of tabs) tab.addEventListener("click", () => selectSection(tab.getAttribute("aria-controls")));
  window.addEventListener("hashchange", () => {
    const next = location.hash.slice(1);
    history.replaceState(null, "", "#" + section);
    selectSection(next);
  });
  $("leave-cancel").addEventListener("click", () => $("leave-dialog").close());
  $("leave-discard").addEventListener("click", async () => {
    $("leave-dialog").close();
    if (await discardLighting()) pendingNavigation();
  });
  $("leave-save").addEventListener("click", async () => {
    $("leave-dialog").close();
    if (await saveLighting()) pendingNavigation();
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
    event.preventDefault();
    back();
  });
  $("show-shortcuts").addEventListener("click", () => show("shortcuts"));
  $("guest-done").addEventListener("click", back);
  $("how-to-play").href = "/connect?from=settings" + (returnPath === "/" ? "" : "&return=" + from);

  function row(title, detail, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "line action";
    const name = document.createElement("span");
    const caption = document.createElement("small");
    text(name, title);
    text(caption, detail);
    const chevron = $("account-summary").querySelector("svg").cloneNode(true);
    chevron.removeAttribute("hidden");
    button.append(name, caption, chevron);
    button.addEventListener("click", onClick);
    return button;
  }
  function personDetail(person) {
    const kind = person.kind === "guest" ? "Guest" : "Household";
    if (person.reauth_required) return kind + " · Sign in again";
    if (person.expired) return kind + " · Expired";
    if (person.kind === "guest" && person.expires_at) return "Guest · Ends " + dateLabel(person.expires_at);
    return kind;
  }
  function showPerson(person) {
    if (!person?.account_id) return;
    selectedPerson = person;
    text($("person-name"), person.display_name || "Spotify listener");
    const renewal = person.kind !== "guest" && !person.reauth_required && dateLabel(person.reauthorize_at);
    text($("person-detail"), personDetail(person) + (renewal ? " · Renew by " + renewal : ""));
    $("person-actions").hidden = false;
    $("person-reconnect").hidden = person.account_id !== overview.account?.account_id || !overview.oauth?.pairing_ready;
    $("disconnect-confirm").hidden = true;
    message("disconnect-error", "");
    show("person");
  }
  function renderAccount() {
    const account = overview.account || {};
    const oauth = overview.oauth || {};
    const hasProfile = !!account.account_id;
    const connected = account.connected && !account.expired && !account.reauth_required;
    const household = hasProfile && account.kind === "household";
    const summary = $("account-summary");
    summary.disabled = !hasProfile;
    summary.querySelector("svg").toggleAttribute("hidden", !hasProfile);
    text($("account-name"), account.display_name || (hasProfile ? "Spotify listener" : "Link a library"));
    text($("account-detail"), hasProfile ? personDetail(account) : "Play a song on Pi Display from the account you want to link.");
    text($("account-badge"), connected ? (overview.health?.receiver?.active ? "Current listener" : "Linked") : "");
    $("pairing-create").hidden = connected && household;
    text($("pairing-create").querySelector("span"), account.reauth_required && household ? "Reconnect household library" : "Link household library");
    $("pairing-create").disabled = pairingBusy || !oauth.pairing_ready;
    $("pairing-guest").disabled = pairingBusy;
    const hours = overview.guest_session_hours;
    text($("pairing-guest").querySelector("small"), household || !oauth.pairing_ready ? "How to link" : hours ? hours + (hours === 1 ? " hour" : " hours") : "Temporary");
    const login = safeWebURL(oauth.login_url);
    const directLogin = login && login.origin === location.origin && oauth.ready && !overview.local_kiosk;
    $("connect-account").hidden = !directLogin || connected;
    if (directLogin) $("connect-account").href = login.href;
    message("oauth-notice", !oauth.pairing_ready ? oauth.reason || oauth.error || "Phone pairing is unavailable." : "");
    text($("guest-listener"), household ? (account.display_name || "This listener") + " has a household library here." : oauth.reason || "No guest is playing.");
    document.body.classList.toggle("kiosk", !!overview.local_kiosk);
  }
  function renderPeople(profiles) {
    const list = $("linked-people");
    const others = profiles.filter(person => person.account_id && person.account_id !== overview.account?.account_id);
    const key = JSON.stringify(others.map(p => [p.account_id, p.display_name, p.kind, p.expires_at, p.reauthorize_at, p.reauth_required]));
    if (list.dataset.rendered === key) return;
    list.dataset.rendered = key;
    list.replaceChildren();
    if (!others.length) return;
    const title = document.createElement("h2");
    text(title, "Also linked");
    list.append(title);
    for (const person of others) list.append(row(person.display_name || "Spotify listener", personDetail(person), () => showPerson(person)));
  }
  $("account-summary").addEventListener("click", () => showPerson(overview.account));
  $("disconnect-show").addEventListener("click", () => {
    if (!selectedPerson) return;
    const name = selectedPerson.display_name || "this listener";
    text($("disconnect-confirm-copy"), "Disconnect " + name + "? This removes their library and deletes their listening history on this display. Spotify and other listeners are unaffected.");
    $("disconnect-confirm").hidden = false;
    $("person-actions").hidden = true;
    $("disconnect-cancel").focus();
  });
  $("disconnect-cancel").addEventListener("click", () => {
    $("disconnect-confirm").hidden = true;
    $("person-actions").hidden = false;
    $("disconnect-show").focus();
  });
  $("disconnect-confirm-button").addEventListener("click", async () => {
    const person = selectedPerson;
    if (!person || !person.account_id) return;
    const button = $("disconnect-confirm-button");
    button.disabled = true;
    try {
      await post("/api/auth/disconnect", { account_id: person.account_id });
      if (selectedPerson === person) show("library");
      message("account-result", "Library disconnected.");
      await refreshOverview();
    } catch (error) {
      if (!handleAuth(error)) message("disconnect-error", errorMessage(error));
    } finally { button.disabled = false; }
  });

  function healthRow(list, label, value, state = "") {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    text(term, label);
    text(detail, value);
    detail.className = state;
    row.append(term, detail);
    list.appendChild(row);
  }
  function renderHealth() {
    const health = overview.health || {};
    const receiver = health.receiver || {};
    const config = health.configuration || {};
    const lighting = health.lighting || {};
    const runtime = diagnosticState?.wled?.runtime;
    const configured = lighting.enabled && lighting.configured_devices > 0;
    const unknown = configured && !runtime?.ok;
    const summary = !health.ok ? health.summary || "Device needs attention" : unknown ? "Check lighting service" :
      diagnosticState ? "Services ready" : "Limited status";
    $("health-summary").classList.toggle("attention", !health.ok || unknown || !diagnosticState);
    text($("health-summary-text"), summary);
    const list = $("health-list");
    list.replaceChildren();
    healthRow(list, "Spotify Connect", receiver.label || "Unavailable", receiver.available ? "" : "attention");
    const lightingLabel = !lighting.enabled ? "Off" : !configured ? "No lights added" :
      unknown ? runtime?.stale ? "Status out of date" : "Status unavailable" : runtime.rendering ? "Following music" : "Ready";
    healthRow(list, "Lighting service", lightingLabel, unknown ? "attention" : "");
    const details = $("health-details-list");
    details.replaceChildren();
    healthRow(details, "Configuration", config.label || "Unknown", config.ok ? "" : "attention");
    healthRow(details, "Running for", durationLabel(health.uptime_seconds));
    healthRow(details, "Lights", lighting.label || "Unknown");
    if (diagnosticState) {
      const system = diagnosticState.system || {};
      const crate = diagnosticState.crate || {};
      const runtime = diagnosticState.wled && diagnosticState.wled.runtime || {};
      const temperature = Number(system.cpu_temperature_c);
      healthRow(details, "CPU temperature", system.cpu_temperature_c == null || !Number.isFinite(temperature) ? "Unavailable on this device" : `${temperature.toFixed(1)} °C`);
      healthRow(details, "Free storage", Number.isFinite(Number(system.disk_free_bytes)) && system.disk_free_bytes != null ? `${(Number(system.disk_free_bytes) / 1073741824).toFixed(1)} GB` : "Unavailable");
      healthRow(details, "Record shelf", crate.building ? "Refreshing" : crate.age_seconds == null ? "Waiting for first refresh" : "Ready");
      healthRow(details, "Live display updates", `${diagnosticState.events && diagnosticState.events.clients || 0} connected`);
      const lyrics = diagnosticState.lyrics || {};
      healthRow(details, "Lyrics", lyrics.circuit_open ? "Waiting before retrying" : "Ready");
    } else {
      healthRow(details, "More details", "Temporarily unavailable");
    }
    lastHealthCheck = new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    text($("health-updated"), "Updated " + lastHealthCheck);
  }

  function pairingResult(pending, incoming) {
    // A listener switch also rotates the epoch, even if the incoming listener
    // already has a library. Only an exact receipt proves this link succeeded.
    if (pending.pairing_id && incoming.account?.connected &&
        pending.pairing_id === incoming.last_linked_pairing_id) return "linked";
    return pending.profile_epoch === incoming.profile_epoch ? "waiting" : "changed";
  }

  function stopCoverStatus() {
    clearTimeout(coverTimer);
    coverRequest++;
    coverBusy = false;
    $("cover-refresh").disabled = true;
    $("cover-progress").hidden = true;
    text($("cover-status"), "Checking covers…");
    text($("cover-refresh"), "Refresh covers");
    $("cover-status").classList.remove("attention");
  }

  function renderCovers(data, requested) {
    const progress = $("cover-progress"), button = $("cover-refresh");
    const {ready, total, eligible, running, checked, planned, pending, problem, retry_after} = data;
    const readyText = `${ready} of ${total} ready`;
    const issues = {
      limited: "Spotify needs a break.", credentials: "Check the Spotify connection.",
      network: "Couldn’t reach Spotify.", spotify: "Spotify is unavailable.",
      storage: "Couldn’t save covers.", failed: "Refresh interrupted.",
    };
    let status;
    if (running) {
      status = `Checked ${checked} of ${planned}. You can leave Settings.`;
      progress.max = Math.max(1, planned);
      progress.value = checked;
    } else if (!total) status = "No records on the Vinyl shelf.";
    else if (!eligible) status = "These records use their original covers.";
    else if (problem) {
      const retry = retry_after ? ` Try again in ${retry_after} s.` : " Try again.";
      status = readyText + " · " + (issues[problem] || issues.failed) + retry;
    } else if (pending && planned && checked === planned && data.saved < planned) {
      status = readyText + ". Other records keep their original covers.";
    } else if (pending && ready < eligible) {
      status = readyText + ` · ${pending} to check`;
    } else {
      const expiry = new Date(data.expires_at * 1000).toLocaleDateString(undefined, {day: "numeric", month: "short"});
      status = readyText + (requested ? " · Already up to date" : " · Refresh by " + expiry);
      if (total > eligible) status += ". Other records use original art.";
    }
    text($("cover-status"), status);
    $("cover-status").classList.toggle("attention", !!problem);
    progress.hidden = !running;
    text(button, running ? "Refreshing…" : "Refresh covers");
    button.disabled = running || !eligible || retry_after > 0;
    if (running || retry_after) {
      const delay = running ? 2400 : Math.min(10, retry_after) * 1000;
      coverTimer = setTimeout(() => updateCoverStatus(), delay);
    }
  }

  async function updateCoverStatus(start = false) {
    if (!authorised || !overview || document.hidden || page !== "health" || coverBusy) return;
    clearTimeout(coverTimer);
    const request = ++coverRequest;
    coverBusy = true;
    if (start) {
      $("cover-refresh").disabled = true;
      text($("cover-status"), "Checking the Vinyl shelf…");
    }
    try {
      const state = start
        ? await post("/api/vinyls/covers/refresh", {profile_epoch: overview.profile_epoch})
        : await api("/api/vinyls/covers");
      if (request === coverRequest) renderCovers(state, start);
    } catch (error) {
      if (request !== coverRequest || handleAuth(error)) return;
      $("cover-progress").hidden = true;
      text($("cover-status"), error.status === 409 ? "Listener changed. Checking again…" : "Checking the display connection…");
      text($("cover-refresh"), "Refresh covers");
      $("cover-refresh").disabled = true;
      if (error.status === 409) refreshOverview();
      coverTimer = setTimeout(() => updateCoverStatus(), 5000);
    } finally {
      if (request === coverRequest) coverBusy = false;
    }
  }
  $("cover-refresh").addEventListener("click", () => updateCoverStatus(true));

  async function refreshOverview() {
    if (refreshing || document.hidden) return;
    refreshing = true;
    $("health-refresh").disabled = true;
    try {
      const opening = !authorised;
      const incoming = await api("/api/owner/overview");
      const changed = overview && incoming.profile_epoch !== overview.profile_epoch;
      overview = incoming;
      setLogin(false);
      $("page-notice").hidden = true;
      if (opening) show(section, false);
      else if (page === "health") updateCoverStatus();
      if (changed) {
        message("account-result", "");
        if (page === "person" || page === "guest-guide") show("library");
      }
      renderAccount();
      if (pairing) {
        message("pairing-status", "");
        const result = pairingResult(pairing, overview);
        if (result === "waiting") return;
        show("library");
        message("account-result", result === "linked" ? "Library linked. Open Library on the display to browse." : "The listener changed. Create a new link if needed.");
        $("library").scrollTop = 0;
      }
      const [diagnostics, people] = await Promise.allSettled([
        api("/api/diagnostics"), api("/api/auth/status"),
        !lightingDirty && !lightingBusy && !editingInput && page !== "edit" ? loadLighting() : null,
      ]);
      if (!authorised) return;
      for (const result of [diagnostics, people]) {
        if (result.status === "rejected" && handleAuth(result.reason)) return;
      }
      diagnosticState = diagnostics.value || null;
      message("health-notice", diagnosticState ? "" : "Some device details are unavailable. Tap Refresh to try again.");
      renderHealth();
      const complete = Array.isArray(people.value?.profiles);
      renderPeople(complete ? people.value.profiles : []);
      message("people-notice", complete ? "" : "Other linked people are unavailable. Trying again soon.");
    } catch (error) {
      $("loading").hidden = true;
      if (handleAuth(error)) return;
      if (!authorised) {
        $("page-notice").hidden = false;
        message("page-error", errorMessage(error));
      } else if (pairing) {
        message("pairing-status", "Could not check linking. Check your phone.");
      } else {
        $("health-summary").classList.add("attention");
        text($("health-summary-text"), "Status unavailable");
        message("health-notice", (lastHealthCheck ? "Last checked at " + lastHealthCheck + ". " : "") + "Tap Refresh to retry.");
        message("people-notice", "Could not check the current listener.");
      }
    } finally {
      refreshing = false;
      $("health-refresh").disabled = false;
      scheduleRefresh();
    }
  }
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    if (authorised && !document.hidden) refreshTimer = setTimeout(refreshOverview, pairing ? 3500 : 30000);
  }
  $("page-retry").addEventListener("click", refreshOverview);
  $("health-refresh").addEventListener("click", refreshOverview);
  $("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const input = $("owner-token");
    const token = input.value.trim();
    if (!token) return;
    $("login-submit").disabled = true;
    message("login-error", "");
    try {
      await post("/api/auth/owner", { token });
      input.value = "";
      await refreshOverview();
    } catch (error) { message("login-error", errorMessage(error)); }
    finally { input.value = ""; $("login-submit").disabled = false; }
  });
  function drawPairingQR(value) {
    const root = $("pairing-qr");
    root.replaceChildren();
    if (typeof window.qrcode !== "function") {
      text(root, "QR unavailable. Use the pairing link below.");
      return;
    }
    try {
      const code = window.qrcode(0, "M");
      code.addData(value, "Byte");
      code.make();
      const count = code.getModuleCount();
      const size = count + 8;
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("shape-rendering", "crispEdges");
      const background = document.createElementNS(svg.namespaceURI, "rect");
      background.setAttribute("width", String(size));
      background.setAttribute("height", String(size));
      background.setAttribute("fill", "#fff");
      const path = document.createElementNS(svg.namespaceURI, "path");
      let cells = "";
      for (let row = 0; row < count; row++) for (let col = 0; col < count; col++) {
        if (code.isDark(row, col)) cells += `M${col + 4},${row + 4}h1v1h-1z`;
      }
      path.setAttribute("d", cells);
      path.setAttribute("fill", "#000");
      svg.append(background, path);
      root.appendChild(svg);
    } catch (_) { text(root, "QR unavailable. Use the pairing link below."); }
  }
  function clearPairing() {
    clearInterval(pairingTimer);
    pairing = null;
    $("pairing-link").replaceChildren();
    $("pairing-open").removeAttribute("href");
    $("pairing-qr").replaceChildren();
    scheduleRefresh();
  }
  function updatePairingExpiry() {
    if (!pairing) return;
    const seconds = Math.max(0, Math.ceil((pairing.expiresAt - Date.now()) / 1000));
    if (!seconds) {
      clearInterval(pairingTimer);
      $("pairing-qr").hidden = true;
      $("pairing-qr").replaceChildren();
      $("pairing-link").replaceChildren();
      $("pairing-open").removeAttribute("href");
      $("pairing-open").hidden = true;
      $("pairing-copy").hidden = true;
      $("pairing-renew").hidden = false;
      text($("pairing-expiry"), "This link has expired.");
      return;
    }
    text($("pairing-expiry"), "One use · expires in " + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0"));
  }
  async function createPairing(profileKind) {
    if (pairingBusy || !authorised) return;
    if (profileKind === "guest" && (overview.account?.kind === "household" || !overview.oauth?.pairing_ready)) {
      show("guest-guide");
      return;
    }
    const expectedEpoch = overview.profile_epoch;
    const originPage = page;
    pairingBusy = true;
    renderAccount();
    const returnPerson = originPage === "person" ? selectedPerson : pairing?.returnPerson;
    const status = originPage === "pairing-panel" ? "pairing-status" : originPage === "person" ? "disconnect-error" : "account-result";
    message(status, "Creating link…");
    try {
      if (!expectedEpoch) throw new Error("Refresh settings before creating a link.");
      const result = await post("/api/auth/pairing", { profile_kind: profileKind, profile_epoch: expectedEpoch });
      if (!authorised || originPage !== page) return;
      const url = safeWebURL(result?.join_url);
      if (!url || !Number.isFinite(result.expires_in) || result.expires_in <= 0) throw new Error("The display did not return a valid link.");
      if (result.profile_kind !== profileKind || result.profile_epoch !== expectedEpoch || overview.profile_epoch !== expectedEpoch) {
        throw new Error("The listener changed. Create a new link.");
      }
      clearPairing();
      pairing = { ...result, returnPerson, expiresAt: Date.now() + result.expires_in * 1000 };
      message("account-result", "");
      message("pairing-status", "");
      const onDisplay = !!overview.local_kiosk;
      $("pairing-open").hidden = onDisplay;
      $("pairing-copy").hidden = onDisplay;
      if (!onDisplay) $("pairing-open").href = url.href;
      $("pairing-renew").hidden = true;
      $("pairing-qr").hidden = false;
      const guest = profileKind === "guest";
      const hours = overview.guest_session_hours;
      const who = overview.account?.display_name;
      const instruction = onDisplay ? "Scan with your phone" : "Open or scan the link";
      const duration = guest && hours ? " for " + hours + (hours === 1 ? " hour" : " hours") : "";
      text($("pairing-description"), instruction + " to link " + (who ? who + "’s" : "the current listener’s") + (guest ? " guest" : " household") + " library" + duration + ".");
      text($("pairing-link"), url.href);
      drawPairingQR(url.href);
      updatePairingExpiry();
      pairingTimer = setInterval(updatePairingExpiry, 1000);
      show("pairing-panel");
      scheduleRefresh();
    } catch (error) {
      if (!handleAuth(error)) message(status, errorMessage(error));
    } finally {
      pairingBusy = false;
      if (authorised) renderAccount();
    }
  }
  $("pairing-create").addEventListener("click", () => createPairing("household"));
  $("person-reconnect").addEventListener("click", () => {
    if (selectedPerson?.account_id === overview.account?.account_id) createPairing(selectedPerson.kind);
  });
  $("pairing-guest").addEventListener("click", () => createPairing("guest"));
  $("pairing-renew").addEventListener("click", () => createPairing(pairing.profile_kind));
  $("pairing-copy").addEventListener("click", async () => {
    if (!pairing || Date.now() >= pairing.expiresAt) return updatePairingExpiry();
    try {
      await navigator.clipboard.writeText($("pairing-link").textContent);
      message("pairing-status", "Link copied.");
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents($("pairing-link"));
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      message("pairing-status", "Link selected. Use your browser’s Copy action.");
    }
  });

  // Keep each light's uncommitted field values (including temporarily blank numbers)
  // in its own editor. Switching devices never serialises or resets other cards.
  const cards = () => [...$("lighting-devices").children];
  const field = (card, name) => card.querySelector('[name="' + name + '"]');
  function readDevice(card) {
    const value = name => field(card, name).value;
    const brightness = field(card, "brightness");
    return {
      host: value("host").trim(), name: value("name").trim(), pixel_count: Number(value("pixel_count")),
      reverse: field(card, "reverse").checked, phase_offset: Number(value("phase_offset")),
      brightness: brightness.value === brightness.defaultValue ? Number(brightness.dataset.level) : Number(brightness.value) / 100,
      gamma: Number(value("gamma")),
    };
  }
  function editLight(card) {
    for (const other of cards()) other.hidden = card !== other;
    show("edit");
  }
  function followsHue(host) {
    const hue = lightingSaved?.hue_follow;
    return !!(host && hue?.enabled && hue.host?.toLowerCase() === host.toLowerCase());
  }
  function renderRows(saved = false) {
    const list = $("lighting-rows");
    const devices = cards();
    list.replaceChildren();
    for (const card of devices) {
      const device = readDevice(card);
      let hue = "";
      if (followsHue(device.host)) {
        const follow = lightingSaved.hue_follow;
        const source = follow.light_id ? "Hue light " + follow.light_id : "Hue";
        const status = follow.stale ? "Status unavailable" : follow.active ? "Active" : "Inactive";
        hue = source + " · " + status + " · ";
      }
      text(card.querySelector(".hue-warning"), followsHue(card.dataset.host) && !followsHue(device.host)
        ? "Changing this address will stop this light following Hue." : "");
      const brightness = Number((device.brightness * 100).toFixed(2));
      list.append(row(device.name || "New light", hue + brightness + "%", () => editLight(card)));
    }
    const count = devices.length;
    const toggle = $("lighting-enabled");
    if (!count) toggle.checked = false;
    toggle.disabled = !count;
    $("lighting-new").disabled = count >= 16;
    const label = count ? "Sync " + (toggle.checked ? "on" : "off") + " · " + count + (count === 1 ? " light" : " lights") : "No lights added";
    text($("lighting-badge"), (saved ? "Saved · " : "") + label);
    $("lighting-badge").hidden = lightingDirty;
  }
  function saveStatus(copy, error = false) {
    $("lighting-save-status").classList.toggle("error", error);
    text($("lighting-save-status"), copy);
  }
  function updateSaveBar() {
    document.querySelector(".save-bar").hidden = !lightingDirty;
    $("lighting-save").disabled = lightingBusy || lightingConflict;
    $("lighting-revert").disabled = lightingBusy;
    text($("lighting-save"), lightingBusy ? "Saving…" : "Save changes");
    text($("lighting-revert"), lightingConflict ? "Discard & reload" : "Discard");
    $("lighting-fields").disabled = lightingBusy || !lightingSaved;
  }
  function hasLightingChanges(saved, enabled, devices) {
    if (!saved || saved.enabled !== enabled || saved.devices.length !== devices.length) return true;
    return devices.some((device, index) => Object.entries(device).some(([key, value]) =>
      saved.devices[index][key] !== value));
  }
  function markLightingDirty() {
    const devices = cards().map(readDevice);
    lightingDirty = lightingConflict || !!$("lighting-devices").querySelector("input:invalid") ||
      hasLightingChanges(lightingSaved, !!devices.length && $("lighting-enabled").checked, devices);
    updateSaveBar();
    if (!lightingConflict) saveStatus("Changes apply when saved.");
    renderRows();
  }
  function createField(device, name, label, options = {}) {
    const wrap = document.createElement("div");
    wrap.className = "field";
    const title = document.createElement("label");
    const input = document.createElement("input");
    input.id = `light-${device._key}-${name}`;
    title.htmlFor = input.id;
    text(title, label);
    input.name = name;
    input.type = options.type || "text";
    input.required = true;
    if (options.min != null) input.min = options.min;
    if (options.max != null) input.max = options.max;
    if (options.step != null) input.step = options.step;
    if (options.maxLength) input.maxLength = options.maxLength;
    if (options.placeholder) input.placeholder = options.placeholder;
    input.defaultValue = options.value ?? device[name] ?? "";
    if (name === "brightness") input.dataset.level = device.brightness ?? 1;
    if (input.type === "number" && input.min >= 0) input.inputMode = input.step === "1" ? "numeric" : "decimal";
    if (name === "host") {
      input.autocapitalize = "none";
      input.spellcheck = false;
      input.pattern = "[A-Za-z0-9._\\-]+";
      input.title = "Use a local IP address or hostname, without http:// or a port.";
    }
    wrap.append(title, input);
    return wrap;
  }
  function lightCard(saved) {
    const device = { ...saved, _key: ++deviceSequence };
    const card = document.createElement("article");
    card.dataset.host = device.host;
    card.hidden = true;
    const fields = document.createElement("div");
    fields.className = "fields";
    fields.append(
      createField(device, "name", "Light name", { maxLength: 64, placeholder: "By the turntable" }),
      createField(device, "brightness", "Brightness (%)", { type: "number", min: 5, max: 100, step: "any", value: Math.round((device.brightness ?? 1) * 10000) / 100 }),
      createField(device, "host", "IP address or hostname", { maxLength: 253, placeholder: "wled.local" }),
      createField(device, "pixel_count", "LED count", { type: "number", min: 1, max: 2048, step: 1, value: device.pixel_count || 46 }),
      createField(device, "phase_offset", "Position (turns)", { type: "number", min: -1, max: 1, step: "any", value: device.phase_offset ?? 0 }),
      createField(device, "gamma", "Colour response (gamma)", { type: "number", min: 0.5, max: 3, step: "any", value: device.gamma ?? 1 }),
    );
    const warning = document.createElement("p");
    warning.className = "hue-warning error";
    const reverse = document.createElement("input");
    reverse.type = "checkbox";
    reverse.name = "reverse";
    reverse.checked = !!device.reverse;
    const label = document.createElement("label");
    label.className = "reverse";
    label.append(reverse, "Reverse direction");
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "button danger";
    text(remove, "Remove light");
    remove.addEventListener("click", () => {
      card.remove();
      markLightingDirty();
      show("lighting");
    });
    const footer = document.createElement("div");
    footer.className = "line";
    footer.append(label, remove);
    const hint = document.createElement("small");
    text(hint, "0.5 turns shifts the pattern halfway. Gamma 1 keeps the original colours.");
    card.append(fields, warning, footer, hint);
    return card;
  }
  function installLighting(status, saved = false) {
    lightingSaved = status;
    lightingDirty = lightingConflict = false;
    $("lighting-devices").replaceChildren(...status.devices.map(lightCard));
    $("lighting-enabled").checked = !!status.enabled && status.devices.length > 0;
    updateSaveBar();
    renderRows(saved);
    message("lighting-error", "");
    $("lighting-retry").hidden = true;
  }
  async function loadLighting(discard = false) {
    if (lightingBusy || (!discard && (lightingDirty || page === "edit"))) return false;
    const ticket = ++lightingLoadSequence;
    if (discard) {
      lightingBusy = true;
      updateSaveBar();
      saveStatus("Reloading lights…");
    }
    try {
      const status = await api("/api/wled/status");
      if (!authorised || ticket !== lightingLoadSequence || (!discard && (lightingDirty || page === "edit"))) return false;
      if (!status?.revision || !Array.isArray(status.devices)) throw new Error("Cannot verify the saved lights. Refresh to try again.");
      if (discard || status.revision !== lightingSaved?.revision ||
          JSON.stringify(status.hue_follow) !== JSON.stringify(lightingSaved?.hue_follow)) installLighting(status);
      message("lighting-error", "");
      $("lighting-retry").hidden = true;
      return true;
    } catch (error) {
      if (ticket !== lightingLoadSequence || handleAuth(error)) return false;
      if (discard) saveStatus("Could not reload lights. Your draft is still here.", true);
      else {
        message("lighting-error", errorMessage(error));
        $("lighting-retry").hidden = false;
        if (!lightingSaved) text($("lighting-badge"), "Lights unavailable");
      }
      return false;
    } finally {
      if (discard) {
        lightingBusy = false;
        updateSaveBar();
      }
    }
  }
  async function discardLighting() {
    if (lightingBusy || !lightingSaved) return false;
    if (lightingConflict) {
      if (!await loadLighting(true)) return false;
    } else installLighting(lightingSaved);
    show("lighting");
    loadLighting();
    return true;
  }
  function addLighting(found) {
    if (cards().length >= 16 || lightingBusy) return;
    const card = lightCard({ name: found?.name || found?.ip || "", host: found?.ip || "", pixel_count: found?.pixel_count || 46 });
    $("lighting-devices").append(card);
    if (cards().length === 1) $("lighting-enabled").checked = true;
    markLightingDirty();
    if (found) {
      show("lighting");
      $("lighting-rows").lastElementChild.scrollIntoView({block:"nearest"});
    } else {
      editLight(card);
      focusField(field(card, "name"));
    }
  }
  function cancelDiscovery() {
    ++discoverySequence;
    clearTimeout(discoveryTimer);
    $("lighting-discover").disabled = false;
  }
  async function discoverLighting(secondPass = false) {
    cancelDiscovery();
    const ticket = discoverySequence;
    $("lighting-discover").disabled = true;
    const target = $("discovery-devices");
    target.replaceChildren();
    message("discovery-status", "Looking for WLED lights…");
    try {
      const result = await api("/api/wled/discovered");
      if (ticket !== discoverySequence || page !== "add") return;
      const devices = Array.isArray(result.devices) ? result.devices : [];
      const known = new Set(cards().map(card => readDevice(card).host.toLowerCase()));
      for (const device of devices) {
        if (!device.ip || known.has(device.ip.toLowerCase())) continue;
        target.append(row(device.name || device.ip, "Add", () => addLighting(device)));
      }
      if (target.children.length) message("discovery-status", "Choose a light to add.");
      else if (devices.length) message("discovery-status", "All discovered lights are already added.");
      else if (secondPass) message("discovery-status", "No lights found. Check the network or add one manually.");
      else discoveryTimer = setTimeout(() => discoverLighting(true), 4500);
    } catch (error) {
      if (ticket === discoverySequence && !handleAuth(error)) message("discovery-status", errorMessage(error));
    } finally {
      if (ticket === discoverySequence) $("lighting-discover").disabled = false;
    }
  }
  function validateLights() {
    const known = new Set();
    for (const card of cards()) {
      const device = readDevice(card);
      let input = card.querySelector("input:invalid");
      let error;
      if (input) error = input.labels[0].textContent + " · " + input.validationMessage;
      else if (!device.name) { input = field(card, "name"); error = "Enter a name for this light."; }
      else if (known.has(device.host.toLowerCase())) {
        input = field(card, "host");
        error = "Each light needs its own IP address or hostname.";
      }
      if (input) {
        editLight(card);
        saveStatus(error, true);
        focusField(input, error);
        return false;
      }
      known.add(device.host.toLowerCase());
    }
    return true;
  }
  async function saveLighting() {
    if (!authorised || lightingBusy || !lightingDirty || lightingConflict || !validateLights()) return false;
    const devices = cards().map(readDevice);
    const enabled = devices.length > 0 && $("lighting-enabled").checked;
    lightingBusy = true;
    ++lightingLoadSequence;
    updateSaveBar();
    saveStatus("Saving lights…");
    try {
      const result = await post("/api/wled/devices", { devices, enabled, revision: lightingSaved.revision });
      if (!result?.revision) throw new Error("Save was not confirmed. Check the lights before retrying.");
      installLighting({ ...lightingSaved, devices, enabled, revision: result.revision }, true);
      show("lighting");
      refreshOverview();
      return true;
    } catch (error) {
      if (error.status === 409) {
        lightingConflict = true;
        saveStatus("Lights changed elsewhere. Your draft is intact. Discard it to load the latest settings.", true);
      } else if (!handleAuth(error)) saveStatus("Could not save. " + errorMessage(error), true);
      return false;
    } finally {
      lightingBusy = false;
      updateSaveBar();
    }
  }
  $("lighting-form").addEventListener("submit", event => { event.preventDefault(); saveLighting(); });
  $("lighting-form").addEventListener("input", markLightingDirty);
  $("lighting-retry").addEventListener("click", () => loadLighting());
  $("lighting-new").addEventListener("click", () => {
    $("discovery-devices").replaceChildren();
    message("discovery-status", "Find WLED lights on the same network as Pi Display.");
    show("add");
  });
  $("lighting-add").addEventListener("click", () => addLighting());
  $("lighting-discover").addEventListener("click", () => discoverLighting());
  $("lighting-revert").addEventListener("click", discardLighting);
  function usesTouchKeyboard() {
    // Phones use their native keyboard. The local, square display needs keys
    // inside its physical circle, even when Chromium reports a fine pointer.
    return !!(overview && overview.local_kiosk && window.createTouchKeyboard &&
      window.matchMedia("(min-width: 1000px) and (min-aspect-ratio: 9/10) and (max-aspect-ratio: 11/10)").matches);
  }
  function closeInputEditor() {
    if (touchKeyboard) touchKeyboard.close();
    $("owner-input-dialog").close();
    $("owner-input-value").value = "";
    editingInput = null;
  }
  function applyInputEditor() {
    if (!editingInput || !editingInput.isConnected) return closeInputEditor();
    const original = editingInput;
    const nextValue = $("owner-input-value").value;
    if (original.type === "number" && (!/^-?(?:\d+(?:\.\d*)?|\.\d+)$/.test(nextValue.trim()) || !Number.isFinite(Number(nextValue)))) {
      message("owner-input-error", "Enter a number using digits, a decimal point or a minus sign.");
      return false;
    }
    const previousValue = original.value;
    original.value = nextValue;
    if (!original.checkValidity()) {
      const validation = original.validationMessage;
      original.value = previousValue;
      message("owner-input-error", validation || "Check this value and try again.");
      return false;
    }
    if (original.value !== previousValue) original.dispatchEvent(new Event("input", { bubbles: true }));
    original.dispatchEvent(new Event("change", { bubbles: true }));
    closeInputEditor();
    return true;
  }
  function stepLight(direction) {
    if (!editingInput) return;
    const editor = $("owner-input-value");
    const value = editor.value.trim() && Number.isFinite(Number(editor.value))
      ? Number(editor.value) : Number(editingInput.value);
    const position = editingInput.name === "phase_offset";
    const next = value + direction * (position ? 1 / 24 : 5);
    editor.value = String(Number(Math.min(Number(editingInput.max),
      Math.max(Number(editingInput.min), next)).toFixed(position ? 6 : 2)));
    editor.dispatchEvent(new Event("input", {bubbles:true}));
    editor.focus({preventScroll:true});
    editor.select();
  }
  $("owner-step-down").addEventListener("click", () => stepLight(-1));
  $("owner-step-up").addEventListener("click", () => stepLight(1));
  function focusField(input, error = "") {
    input.focus();
    if (!usesTouchKeyboard() || editingInput || input.disabled || input.readOnly) return;
    if (!touchKeyboard) touchKeyboard = window.createTouchKeyboard({ element: $("owner-touch-keyboard"), onDone: applyInputEditor });
    editingInput = input;
    const label = input.labels && input.labels[0] ? input.labels[0].textContent : "Light setting";
    text($("owner-input-title"), label);
    const numeric = input.type === "number";
    text($("owner-input-hint"), numeric ? `${input.min ? `Minimum ${input.min}. ` : ""}${input.max ? `Maximum ${input.max}. ` : ""}Tap Done to use this value.` : input.name === "host" ? "Use an IP address or hostname, without http:// or a port." : "Use the keyboard below, then tap Done.");
    const increment = input.name === "phase_offset" ? "1/24 turn" : input.name === "brightness" ? "5%" : "";
    $("owner-step-down").hidden = $("owner-step-up").hidden = !increment;
    if (increment) {
      text($("owner-input-hint"), "Adjust by " + increment + " or enter a value from " + input.min + " to " + input.max + ".");
      $("owner-step-down").setAttribute("aria-label", "Decrease by " + increment);
      $("owner-step-up").setAttribute("aria-label", "Increase by " + increment);
    }
    const editor = $("owner-input-value");
    editor.value = input.value;
    if (input.maxLength > 0) editor.maxLength = input.maxLength;
    else editor.removeAttribute("maxlength");
    message("owner-input-error", error);
    $("owner-input-dialog").showModal();
    touchKeyboard.open(editor, { numeric, decimals: input.step === "any", signed: Number(input.min) < 0, doneLabel: "Done" });
    editor.focus({preventScroll:true});
    editor.select();
  }
  $("lighting-devices").addEventListener("click", event => {
    if (event.target.matches('input[type="number"],input[type="text"]')) focusField(event.target);
  });
  $("owner-input-cancel").addEventListener("click", closeInputEditor);
  $("owner-input-dialog").addEventListener("cancel", event => { event.preventDefault(); closeInputEditor(); });
  $("owner-input-value").addEventListener("input", () => message("owner-input-error", ""));
  $("owner-input-value").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); applyInputEditor(); }
  });
  window.addEventListener("resize", () => {
    if (editingInput && !usesTouchKeyboard()) closeInputEditor();
  });
  window.addEventListener("beforeunload", event => {
    if (!lightingDirty && !lightingBusy) return;
    event.preventDefault();
    event.returnValue = "";
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { clearTimeout(refreshTimer); stopCoverStatus(); cancelDiscovery(); }
    else { updatePairingExpiry(); refreshOverview(); }
  });
  window.addEventListener("pagehide", () => {
    stopCoverStatus();
    clearTimeout(refreshTimer);
    cancelDiscovery();
    clearInterval(pairingTimer);
    $("owner-token").value = "";
    closeInputEditor();
  });
  window.addEventListener("pageshow", event => {
    if (!event.persisted) return;
    if (pairing) {
      clearInterval(pairingTimer);
      pairingTimer = setInterval(updatePairingExpiry, 1000);
      updatePairingExpiry();
    }
    refreshOverview();
  });
  const KIOSK_RETURN_MS = 5 * 60 * 1000;
  let lastInputAt = Date.now();
  for (const type of ["pointerdown", "keydown", "input", "scroll"]) {
    document.addEventListener(type, () => { lastInputAt = Date.now(); }, {capture:true, passive:true});
  }
  setInterval(() => {
    if (!overview?.local_kiosk || lightingBusy || lightingDirty || pairingBusy) return;
    if (editingInput && $("owner-input-value").value !== editingInput.value) return;
    if (Date.now() < pairing?.expiresAt || Date.now() - lastInputAt < KIOSK_RETURN_MS) return;
    location.assign("/");
  }, 15000);
  refreshOverview();
})();
