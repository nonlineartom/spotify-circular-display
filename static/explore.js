/* The cover browser owns no playback state. The kiosk supplies a small bridge. */
(function (root) {
  "use strict";

  const SECTION_NAMES = {discover:"All",made_for_you:"For you",vinyls:"Vinyl",rotation:"Top listening",deeper:"Deeper cuts",yours:"Playlists",saved:"Albums",recent:"Recently played",house:"House picks"};
  function buildLibraryItems(data) {
    const unique = new Map();
    for (const section of (data && data.sections) || []) {
      for (const item of section.items || []) {
        if (!item || !/^spotify:(album|playlist):/.test(item.uri || "")) continue;
        if (!unique.has(item.uri)) unique.set(item.uri, {...item, sections:[]});
        const record = unique.get(item.uri);
        if (!record.sections.includes(section.id)) record.sections.push(section.id);
      }
    }
    return [...unique.values()];
  }

  function discoveryRank(item) {
    const sections = item.sections || [];
    return sections.includes("deeper") ? 0 : sections.includes("house") ? 1 : sections.includes("recent") ? 2 : 3;
  }

  function filterLibraryItems(items, options = {}) {
    const section = options.section || "discover";
    const searchable = value => String(value).normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase().replace(/[’‘]/g, "'");
    const words = searchable(options.query || "").trim().split(/\s+/).filter(Boolean);
    let results = items.filter(item => {
      const text = searchable(`${item.title || ""} ${item.subtitle || ""}`);
      return (section === "discover" || section === "all" || (item.sections || []).includes(section)) && words.every(word => text.includes(word));
    });
    const sort = options.sort || "recommended";
    if (sort === "title" || sort === "artist") {
      const field = sort === "artist" ? "subtitle" : "title";
      results.sort((a,b) => String(a[field] || "").localeCompare(String(b[field] || "")));
    } else if (section === "discover") results.sort((a,b) => discoveryRank(a) - discoveryRank(b));
    return results;
  }

  function discoveryReason(item) {
    const sections = item.sections || [];
    if (item.quick_kind === "discover_weekly") return "Your weekly discoveries";
    if (item.quick_kind === "release_radar") return "New music from artists you follow";
    if (sections.includes("made_for_you")) return "Made for your Spotify account";
    if (sections.includes("vinyls")) return "From your vinyl collection";
    if (sections.includes("deeper")) return "More from artists you've played";
    if (sections.includes("house")) return "A pick from the house collection";
    if (sections.includes("recent")) return "Worth another spin";
    if (sections.includes("rotation")) return "From your top listening";
    if (sections.includes("saved")) return "From your saved albums";
    return "From your playlists";
  }

  function formatAlbumMetadata(metadata = {}) {
    if (!metadata || typeof metadata !== "object") return "";
    const date = String(metadata.release_date || ""), precision = metadata.release_date_precision;
    let released = "";
    if (/^\d{4}(?:-\d{2}(?:-\d{2})?)?$/.test(date)) {
      const [year,month = 1,day = 1] = date.split("-").map(Number);
      const parsed = new Date(Date.UTC(year, month - 1, day));
      if (year >= 1000 && parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1 && parsed.getUTCDate() === day) {
        const level = precision || (date.length === 4 ? "year" : date.length === 7 ? "month" : "day");
        if (level === "year") released = String(year);
        else if (level === "month" && date.length >= 7) released = new Intl.DateTimeFormat("en-GB",{month:"long",year:"numeric",timeZone:"UTC"}).format(parsed);
        else if (level === "day" && date.length === 10) released = new Intl.DateTimeFormat("en-GB",{day:"numeric",month:"long",year:"numeric",timeZone:"UTC"}).format(parsed);
      }
    }
    const label = typeof metadata.label === "string" ? metadata.label.trim() : "";
    const facts = [];
    if (released) facts.push(`Released ${released}${label ? ` on ${label}` : ""}.`);
    const length = [];
    if (Number.isInteger(metadata.total_tracks) && metadata.total_tracks > 0) length.push(`${metadata.total_tracks} ${metadata.total_tracks === 1 ? "track" : "tracks"}`);
    if (Number.isFinite(metadata.duration_ms) && metadata.duration_ms >= 60000) {
      const minutes = Math.round(metadata.duration_ms / 60000);
      length.push(`${minutes} ${minutes === 1 ? "minute" : "minutes"}`);
    }
    if (length.length) facts.push(length.join(", ") + ".");
    if (label && !released) facts.push(`Label: ${label}.`);
    return facts.join(" ");
  }

  function pageLibraryItems(items, page, pageSize = 6) {
    const size = Math.max(1, Math.min(50, Math.floor(Number(pageSize)) || 6));
    const pageCount = Math.max(1, Math.ceil(items.length / size));
    const current = Math.max(0, Math.min(pageCount - 1, Math.floor(Number(page)) || 0));
    return {items:items.slice(current * size, (current + 1) * size), page:current, pageCount, total:items.length};
  }

  function libraryHoneycombPosition(index) {
    if (!index) return {x:0,y:0};
    const directions = [[-1,1],[-1,0],[0,-1],[1,-1],[1,0],[0,1]];
    let n = 1;
    for (let ring = 1; ring <= 20; ring++) {
      let q = ring, r = 0;
      for (const [dq,dr] of directions) {
        for (let step = 0; step < ring; step++) {
          if (n++ === index) return {x:166 * (q + r / 2), y:166 * Math.sqrt(3) / 2 * r};
          q += dq; r += dr;
        }
      }
    }
    return {x:0,y:0};
  }

  // A full-size centre and a smooth fringe. Integrating the size falloff also
  // compresses positions, so shrinking covers don't leave a sparse fixed grid.
  // This is an approximation, not Apple's unpublished projection. See docs.
  function libraryLens(distance) {
    const inner = .3, range = 1.4;
    const t = Math.max(0, Math.min(1, (distance - inner) / range));
    return {scale:1 - t*t*(3 - 2*t), radius:distance <= inner ? distance : inner + range*(t - t*t*t + .5*t*t*t*t)};
  }

  function projectLibraryCover(point, options = {}) {
    const {panX=0, panY=0, zoom=1, width=760, height=450, reduceMotion=false} = options;
    const x = point.x*zoom + panX, y = point.y*zoom + panY;
    if (reduceMotion) return {x,y,scale:zoom,visible:Math.abs(x)<width/2+72*zoom && Math.abs(y)<height/2+72*zoom};
    const distance = Math.hypot(x/(width/2), y/(height/2));
    const lens = libraryLens(distance), ratio = distance ? lens.radius/distance : 1;
    return {x:x*ratio,y:y*ratio,scale:zoom*lens.scale,visible:lens.scale>.025};
  }

  function unprojectLibraryPoint(point, options = {}) {
    const {width=760,height=450,reduceMotion=false} = options;
    if (reduceMotion) return {...point};
    const radius = Math.hypot(point.x/(width/2), point.y/(height/2));
    if (radius <= .3) return {...point};
    let low=.3, high=1.7;
    for(let i=0;i<24;i++) {const mid=(low+high)/2;if(libraryLens(mid).radius<Math.min(.999,radius))low=mid;else high=mid;}
    const ratio=(low+high)/2/radius;
    return {x:point.x*ratio,y:point.y*ratio};
  }

  function zoomLibraryAt(view, nextZoom, anchor = {x:0,y:0}, options = {}) {
    const zoom=Math.max(.6,Math.min(1.5,nextZoom)), raw=unprojectLibraryPoint(anchor,options), ratio=zoom/view.zoom;
    return {zoom,panX:raw.x-(raw.x-view.panX)*ratio,panY:raw.y-(raw.y-view.panY)*ratio};
  }

  function stepLibraryMotion(motion, bounds, seconds, stopSpeed = 4) {
    const dt=Math.max(0,Math.min(.034,seconds));
    function axis(position, velocity, min, max) {
      const edge=Math.max(min,Math.min(max,position));
      if(position!==edge) {
        const displacement=position-edge, spring=18, c=velocity+spring*displacement, decay=Math.exp(-spring*dt);
        return [edge+(displacement+c*dt)*decay,(velocity-spring*c*dt)*decay];
      }
      const next=velocity*Math.exp(-5*dt);
      return [position+(velocity-next)/5,next];
    }
    let [x,vx]=axis(motion.x,motion.vx,bounds.minX,bounds.maxX);
    let [y,vy]=axis(motion.y,motion.vy,bounds.minY,bounds.maxY);
    const targetX=Math.max(bounds.minX,Math.min(bounds.maxX,x)),targetY=Math.max(bounds.minY,Math.min(bounds.maxY,y));
    const done=Math.hypot(vx,vy)<stopSpeed && Math.hypot(x-targetX,y-targetY)<.5;
    if(done) {x=targetX;y=targetY;vx=0;vy=0;}
    return {x,y,vx,vy,done};
  }

  const helpers = {buildLibraryItems,filterLibraryItems,discoveryReason,formatAlbumMetadata,pageLibraryItems,libraryHoneycombPosition,projectLibraryCover,unprojectLibraryPoint,zoomLibraryAt,stepLibraryMotion};
  if (typeof module !== "undefined" && module.exports) module.exports = helpers;
  if (!root || !root.document) return;

  root.createDisplayExplorer = function createDisplayExplorer(bridge) {
    const $ = id => document.getElementById(id);
    const explore = $("explore-modal"), controls = $("controls-modal");
    const grid = $("explore-grid"), map = $("explore-map"), belt = $("explore-map-belt");
    let mode = null, restoreFocus = null, selected = null, selectedFocusUri = null;
    let items = [], section = "discover", page = 0, layout = "shelf", loading = false, building = false, loadError = "", refreshing = null;
    let requestEpoch = 0, libraryEpoch = 0, controlEpoch = 0;
    let detailAbort = null, refreshAbort = null, refreshTimer = null, controlTimer = null;
    let playPending = false, pendingQueue = false, playController = null, controlPending = false;
    let zoom = 1, panX = 0, panY = 0, pointers = new Map(), drag = null, movedUntil = 0;
    let gridScrollTop = 0;
    let detailMotion = null, selectedMetadata = null, restoringCoverFocus = false;
    let mapCovers = [], mapFrame = null, mapMotion = null, mapFrameTime = 0;
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let libraryFingerprint = "", libraryProfileEpoch = null;
    let personalStatus = null;
    let libraryView = "browse", detailPage = "overview";
    let searchScroll = 0, restoreKeyboard = false, moreScroll = 0;
    const shelf = $("explore-shelf");
    let shelfItems = [], shelfIndex = 0, shelfDrag = null;
    let undoTimer = null, undoToken = null, vinylController = null;
    const searchKeyboard = root.createTouchKeyboard({
      element:$("explore-keyboard-keys"),
      onDone:()=>hideSearchKeyboard(true),
    });
    const collectionEditor = root.createCollectionEditor({
      getProfile:()=>bridge.getProfile(), acceptProfile:(data,revision)=>bridge.acceptProfile(data,revision),
      onProfileChanged:(data,revision)=>{bridge.acceptProfile(data,revision);invalidateProfile();},
      activity:()=>bridge.activity(), onChanged:inventoryChanged, onExit:()=>close(),
    });
    try {
      const saved = localStorage.recordBrowserLayout;
      if (["shelf","mosaic","grid"].includes(saved)) layout = saved;
    } catch (_) {}

    function inventoryChanged() {
      libraryFingerprint="";libraryEpoch++;
      if(refreshAbort)refreshAbort.abort();refreshAbort=null;refreshing=null;
      if(mode==="explore")refreshLibrary();
    }

    function glyph(name) {
      const ns = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(ns,"svg"), use = document.createElementNS(ns,"use");
      svg.setAttribute("class","panel-icon"); svg.setAttribute("aria-hidden","true");
      use.setAttribute("href","/static/panel-icons.svg#" + name);
      svg.appendChild(use);
      return svg;
    }

    function button(text, className, action) {
      const el = document.createElement("button"); el.type = "button"; el.className = className; el.textContent = text;
      el.addEventListener("click", action); return el;
    }

    function artwork(item, lazy = false) {
      const fallback = document.createElement("span"); fallback.className = "cover-fallback"; fallback.textContent = item.title || "Untitled record";
      if (!/^(https?:\/\/|\/static\/)/.test(item.image || "")) return fallback;
      const img = document.createElement("img"); img.className = "cover-art"; img.src = item.image; img.alt = ""; img.draggable = false; img.decoding = "async";
      if (lazy) img.loading = "lazy";
      img.addEventListener("error", () => img.replaceWith(fallback), {once:true}); return img;
    }

    // Chromium's own words for a dropped connection or a non-JSON reply mean
    // nothing on a wall display.
    function friendlyError(error) {
      return error instanceof TypeError || error instanceof SyntaxError ? "The display isn't responding. Please try again shortly." : error.message;
    }
    function status(message) { $("explore-status").textContent = message || ""; }
    function isOpen() { return mode !== null; }

    function invalidateProfile(retryDelay = 0) {
      collectionEditor.close(false);
      resetBrowser();
      personalStatus=null;
      shelfItems=[]; shelfIndex=0;
      zoom=1;panX=panY=0;
      shelf.replaceChildren();
      for (const id of ["shelf-title","shelf-subtitle","explore-hint","explore-count","explore-status","explore-empty-copy"]) $(id).textContent="";
      $("explore-other-sections").replaceChildren();
      $("controls-art").replaceChildren();
      $("controls-art").dataset.key="";
      $("controls-title").textContent=$("controls-artist").textContent="";
      $("controls-status").textContent="";
      // Receiver identity is a boundary for every private surface, including
      // hidden cover nodes and outstanding detail/play requests.
      libraryEpoch++;
      if(refreshAbort) refreshAbort.abort();
      refreshAbort=null;refreshing=null;loading=false;building=false;
      clearTimeout(refreshTimer);refreshTimer=null;
      stopMapMotion();pointers.clear();drag=null;
      clearSelection();selectedFocusUri=null;
      items=[];libraryFingerprint="";libraryProfileEpoch=null;
      section="discover";page=0;gridScrollTop=0;loadError="";
      belt.replaceChildren();grid.replaceChildren();mapCovers=[];
      if(mode==="explore") {
        render();
        refreshTimer=setTimeout(()=>{refreshTimer=null;refreshLibrary();},retryDelay);
      }
    }

    function acceptLibraryProfile(data, revision) {
      if(!bridge.getProfile) return true;
      if(data && typeof data.profile_epoch==="string" && bridge.acceptProfile && bridge.acceptProfile(data,revision)) return true;
      invalidateProfile(3000);
      return false;
    }

    function show(which) {
      if (mode === which) return;
      if (mode) close(false);
      restoreFocus = $(which === "explore" ? "open-records" : "open-controls");
      bridge.onOpen(); mode = which;
      explore.hidden = which !== "explore"; controls.hidden = which !== "controls";
      bridge.setModal(true, which === "explore" ? explore : controls);
      if (which === "explore") {
        $("explore-close").focus({preventScroll:true});
        render(); refreshLibrary();
      } else {
        $("controls-status").textContent="";
        $("controls-close").focus({preventScroll:true}); updateControls();
        controlTimer = setInterval(updateControls, 1000);
        checkBacklight();
      }
    }

    function close(restore = true) {
      if (!mode) return;
      const old = mode; mode = null;
      collectionEditor.close(false);
      stopMapMotion();
      resetBrowser();
      clearTimeout(refreshTimer); refreshTimer=null; clearInterval(controlTimer);
      libraryEpoch++; controlEpoch++;
      if (refreshAbort) refreshAbort.abort();
      refreshAbort=null; refreshing=null; loading=false; controlPending=false;
      clearSelection();
      pointers.clear(); drag = null;
      explore.hidden = true; controls.hidden = true;
      bridge.setModal(false, old === "explore" ? explore : controls);
      if (restore && restoreFocus && restoreFocus.isConnected && !restoreFocus.closest("[hidden]")) restoreFocus.focus({preventScroll:true});
      else if (restore) $("open-records").focus({preventScroll:true});
      restoreFocus = null;
    }

    function resetBrowser() {
      libraryView = "browse";
      restoreKeyboard = false;
      searchScroll = moreScroll = 0;
      searchKeyboard.close();
      $("explore-search").value = "";
      $("explore-search").setAttribute("aria-expanded","false");
      $("explore-search-clear").hidden = true;
      $("search-matches").replaceChildren();
      $("search-match-count").textContent = "";
      shelfDrag = null;
      if (vinylController) vinylController.abort();
      vinylController = null;
      for (const id of ["confirm-remove","cancel-remove","vinyl-undo-button","detail-back"]) $(id).disabled=false;
      clearUndo();
    }

    function updateHeading() {
      let title = "Library";
      if (selected) {
        title = detailPage === "confirm" ? "Remove record"
          : detailPage === "facts" ? "Details"
          : selected.uri.startsWith("spotify:playlist:") ? "Playlist" : "Album";
      } else if (libraryView === "more") title = "Collections";
      else if (libraryView === "search") title = "Search";
      $("explore-heading").textContent = title;
      $("detail-back").hidden = !selected && libraryView === "browse";
      $("explore-find").hidden = !$("detail-back").hidden;
      $("explore-results").hidden = libraryView !== "browse";
      $("explore-collections").hidden = libraryView !== "more";
      $("explore-search-view").hidden = libraryView !== "search";
      $("detail-overview").hidden = detailPage !== "overview";
      $("detail-facts").hidden = detailPage !== "facts";
      $("detail-confirm").hidden = detailPage !== "confirm";
    }

    function updateTabs() {
      const ids = Object.keys(SECTION_NAMES).filter(id => items.some(item => item.sections.includes(id)));
      const primary = ["discover","made_for_you","vinyls"];
      if (!primary.includes(section) && !ids.includes(section)) section = "discover";
      for (const el of $("explore-tabs").querySelectorAll("[data-section]")) {
        el.setAttribute("aria-pressed",String(section === el.dataset.section));
      }
      const more = $("explore-more"), isSecondary = !primary.includes(section);
      more.querySelector("span").textContent = isSecondary ? SECTION_NAMES[section] : "More";
      more.setAttribute("aria-pressed",String(isSecondary));
      more.setAttribute("aria-label",isSecondary ? SECTION_NAMES[section] + ", more collections and views" : "More collections and views");
      if (libraryView !== "more") return;
      const focused = document.activeElement?.dataset.section;
      const container = $("explore-other-sections");
      container.replaceChildren(...ids.filter(id => !primary.includes(id)).map(id => {
        const el = button(SECTION_NAMES[id],"music-row",()=>chooseSection(id));
        el.dataset.section = id;
        if (section === id) el.setAttribute("aria-current","true");
        el.appendChild(glyph(section === id ? "check" : "next"));
        return el;
      }));
      for (const el of $("explore-collections").querySelectorAll("[data-layout]")) {
        el.setAttribute("aria-pressed",String(layout === el.dataset.layout));
      }
      container.parentElement.scrollTop = moreScroll;
      if (focused && ids.includes(focused)) container.querySelector('[data-section="'+focused+'"]')?.focus({preventScroll:true});
    }

    function chooseSection(id) {
      if (section !== id) {
        section = id; page = gridScrollTop = shelfIndex = 0; shelfItems = [];
        resetMap();
      }
      showLibraryPage("browse");
    }

    function showLibraryPage(view) {
      cancelDetailMotion();
      stopMapMotion(); pointers.clear(); drag=null; shelfDrag=null;
      if (libraryView === "search" && view !== "search") {
        hideSearchKeyboard(false);
        $("explore-search").value = "";
        $("explore-search-clear").hidden = true;
        $("search-matches").replaceChildren();
        searchScroll = 0;
      }
      libraryView = view;
      render();
      if (view === "search") openSearchKeyboard();
      else (view === "more" ? $("detail-back") : $("explore-tabs").querySelector('[aria-pressed="true"]')).focus({preventScroll:true});
    }

    function results() {
      // Search spans every collection, including the listener's weekly playlists.
      return libraryView === "search"
        ? filterLibraryItems(items, {section:"discover",query:$("explore-search").value})
        : filterLibraryItems(items, {section});
    }

    function renderQuickLinks() {
      const personal = section === "made_for_you";
      $("explore-add-vinyl").hidden = section !== "vinyls" || !libraryProfileEpoch || !!loadError;
      $("personal-refresh").hidden = !personal || !!loadError || !items.some(item=>item.sections.includes(section));
      $("personal-refresh").disabled = loading || building;
      $("personal-refresh").textContent = loading || building ? "Refreshing…" : "Refresh";
      $("explore-results").classList.toggle("has-context", !$("explore-add-vinyl").hidden || !$("personal-refresh").hidden);
    }

    function openSearchKeyboard() {
      if (mode !== "explore" || selected || libraryView !== "search") return;
      $("explore-search").setAttribute("aria-expanded","true");
      searchKeyboard.open($("explore-search"),{doneLabel:"Show results"});
      searchScroll = 0;
      renderSearchMatches(results());
    }

    function hideSearchKeyboard(focusSearch = false) {
      searchKeyboard.close();
      $("explore-search").setAttribute("aria-expanded","false");
      if (focusSearch) {
        renderSearchMatches(results());
        $("explore-search").focus({preventScroll:true});
      }
    }

    function renderSearchMatches(filtered) {
      const typing = searchKeyboard.isOpen();
      $("search-match-count").textContent = filtered.length
        ? filtered.length + (filtered.length === 1 ? " result" : " results") + " in your library" : "";
      const matches = (typing ? filtered.slice(0,3) : filtered).map(item => {
        const el = button("", "music-row search-match", event => showDetail(item,event.currentTarget));
        el.dataset.uri = item.uri;
        el.setAttribute("aria-label",item.title + " — " + (item.subtitle || "") + ". View details");
        const art = document.createElement("span"); art.className = "search-match-art"; art.appendChild(artwork(item,!typing));
        const copy = document.createElement("span"); copy.className = "search-match-copy";
        const title = document.createElement("strong"), artist = document.createElement("span");
        title.textContent = item.title; artist.textContent = item.subtitle || discoveryReason(item);
        copy.append(title, artist); el.append(art, copy, glyph("next")); return el;
      });
      if (!matches.length) {
        const empty = document.createElement("p"); empty.className = "search-no-matches";
        const busy = !items.length && (loading || building);
        empty.textContent = busy ? "Loading your library…" : loadError || "No matches in your library.";
        matches.push(empty);
        const query = $("explore-search").value.trim();
        if (!busy && !loadError && libraryProfileEpoch && query.length >= 2 && query.length <= 120) {
          matches.push(button("Find on Spotify to add to Vinyl", "utility-button", () => {
            collectionEditor.open({source:"search",query});
          }));
        } else if (loadError && !busy) {
          matches.push(button("Try again","utility-button",()=>refreshLibrary()));
        }
      }
      $("search-matches").replaceChildren(...matches);
      $("search-matches").scrollTop = searchScroll;
    }

    function renderEmpty() {
      const busy = loading || building;
      const profile = bridge.getProfile().state;
      const personal = section === "made_for_you";
      const unlinked = personal ? personalStatus?.status === "link_required" :
        !items.length && (profile === "unlinked" || profile === "reauth_required");
      const title = $("explore-empty-title"), copy = $("explore-empty-copy");
      title.textContent = busy ? "Loading your library…" : loadError ? "Library unavailable"
        : section === "vinyls" ? "Your Vinyl shelf is empty"
        : unlinked ? "Link your Spotify library"
        : personal ? "No playlists here yet" : "No records here yet";
      copy.textContent = busy ? "" : loadError || (section === "vinyls"
        ? "Add an album you own to the shared collection." : personal
        ? personalStatus?.message || "Save a mix or weekly playlist in Spotify and refresh."
        : unlinked ? "Connect the Spotify account playing on this display." : "Try another collection.");
      $("explore-retry").hidden = busy || (!loadError && (!personal || unlinked));
      $("explore-retry").textContent = loadError ? "Try again" : "Refresh playlists";
      $("explore-connect").hidden = busy || !!loadError || !unlinked || section === "vinyls";
    }

    function render() {
      if (mode !== "explore" || selected) return;
      cancelDetailMotion();
      stopMapMotion(); pointers.clear(); drag=null;
      updateHeading();
      updateTabs();
      const filtered = results();
      if (libraryView === "search") { renderSearchMatches(filtered); return; }
      $("explore-surprise").disabled = !filtered.some(item=>item.playable!==false);
      if (libraryView === "more") return;
      renderQuickLinks();
      const batch = pageLibraryItems(filtered,page,37); page=batch.page;
      const mosaic = layout === "mosaic", any = filtered.length > 0;
      const showingShelf = layout === "shelf" && any;
      $("explore-results").classList.toggle("is-shelf",showingShelf);
      shelf.hidden = $("shelf-caption").hidden = !showingShelf;
      map.hidden = $("explore-hint").hidden = $("explore-map-tools").hidden = !mosaic || !any;
      grid.hidden = layout !== "grid" || !any;
      $("explore-empty").hidden = any;
      if (!any) renderEmpty();
      belt.replaceChildren(); grid.replaceChildren(); mapCovers=[];
      if (showingShelf) renderShelf(filtered);
      else shelf.replaceChildren();
      if (mosaic) {
        batch.items.forEach((item,index) => {
          const el = coverButton(item,"map-cover");
          const point = libraryHoneycombPosition(index);
          el.appendChild(artwork(item)); mapCovers.push({el,point,item});
          el.addEventListener("focus",()=>{
            if (restoringCoverFocus) return;
            stopMapMotion(); panX=-point.x*zoom;panY=-point.y*zoom;positionMap();
          });
          belt.appendChild(el);
        });
        clampMap(); positionMap();
      } else if (layout === "grid") {
        for (const item of filtered) {
          const el=coverButton(item,"grid-cover");
          const pic=document.createElement("span");pic.className="cover-picture";pic.appendChild(artwork(item,true));
          const title=document.createElement("span");title.className="cover-title";title.textContent=item.title;
          const artist=document.createElement("span");artist.className="cover-artist";artist.textContent=item.subtitle || discoveryReason(item);
          el.append(pic,title,artist);grid.appendChild(el);
        }
        grid.scrollTop = gridScrollTop;
      }
      updateGridArrows();
      $("explore-prev").hidden = $("explore-next").hidden = !mosaic || batch.pageCount < 2;
      $("explore-prev").disabled = !mosaic || page <= 0; $("explore-next").disabled = !mosaic || page >= batch.pageCount-1;
      const total = filtered.length + (filtered.length===1?" record":" records");
      $("explore-count").textContent = any ? total + (mosaic ? " · " + (page+1) + " of " + batch.pageCount : "") : "";
      status(loadError && any ? "Showing the last library. Refresh is unavailable." : "");
    }

    function coverButton(item, style) {
      const el = button("",style,event=>{
        if (style !== "map-cover" || event.detail === 0 || performance.now() >= movedUntil) showDetail(item,event.currentTarget);
      });
      el.dataset.uri = item.uri;
      el.setAttribute("aria-label",item.title + " — " + (item.subtitle || "") + ". View details");
      return el;
    }

    // Keep a three-sleeve window in the DOM even for large libraries. Buttons
    // move with the sleeves, so hit testing follows the actual artwork.
    function placeSleeves(offset, animate = false) {
      for (const el of shelf.children) {
        const d = Math.max(-1.5,Math.min(1.5,Number(el.dataset.side) + offset));
        const edge = Math.min(1,Math.abs(d));
        el.style.transition = animate && !reducedMotion.matches
          ? "transform 260ms var(--ease-glide),opacity 260ms ease" : "none";
        el.style.transform = "translateX(" + (d*333) + "px) rotateY(" + (-17*d) + "deg) scale(" + (1-edge*.206) + ")";
        el.style.opacity = String(1-edge*.22-Math.max(0,Math.abs(d)-1));
        el.style.zIndex = String(10-Math.round(5*Math.abs(d)));
      }
    }

    function renderShelf(records, step = 0, offset = 0) {
      const prev = shelfItems[shelfIndex];
      const index = prev ? records.findIndex(item=>item.uri===prev.uri) : -1;
      shelfItems = records;
      const count = records.length;
      shelfIndex = ((index >= 0 ? index : Math.min(shelfIndex,count-1)) + step + count) % count;
      const current = records[shelfIndex];
      const sides = count > 2 ? [-1,0,1] : count === 2 ? (shelfIndex ? [-1,0] : [0,1]) : [0];
      const focused = shelf.contains(document.activeElement);
      shelf.replaceChildren(...sides.map(side=>{
        const item = records[(shelfIndex+side+count)%count];
        const el = button("","shelf-cover",event=>{
          // Pointer activation is handled on release, keyboard activation here.
          if (event.detail === 0) chooseSleeve(side);
        });
        el.dataset.side = side; el.dataset.uri = item.uri;
        const label = side === 0 ? "Open " : side < 0 ? "Previous record, " : "Next record, ";
        el.setAttribute("aria-label",label+item.title+" — "+(item.subtitle||""));
        el.appendChild(artwork(item));
        return el;
      }));
      $("shelf-title").textContent = current.title;
      $("shelf-subtitle").textContent = current.subtitle || discoveryReason(current);
      if ((step || offset) && !reducedMotion.matches) {
        placeSleeves(step+offset);
        void shelf.offsetWidth;
      }
      placeSleeves(0,!!(step || offset));
      if (focused) shelf.querySelector('[data-side="0"]').focus({preventScroll:true});
    }

    function chooseSleeve(step, offset = 0) {
      if (!shelfItems.length || selected || mode !== "explore") return;
      if (shelfItems.length === 2 && !shelfItems[shelfIndex + step]) {
        placeSleeves(0, true);
        return;
      }
      if (step) renderShelf(shelfItems,step,offset);
      else showDetail(shelfItems[shelfIndex],shelf.querySelector('[data-side="0"]'));
    }

    shelf.addEventListener("pointerdown",event=>{
      if (!event.isPrimary || event.button !== 0) {
        shelfDrag=null; placeSleeves(0,true); return;
      }
      const el=event.target.closest(".shelf-cover");
      shelfDrag={id:event.pointerId,x:event.clientX,y:event.clientY,side:el?Number(el.dataset.side):null,moved:false,offset:0};
      shelf.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    shelf.addEventListener("pointermove",event=>{
      if (!shelfDrag || shelfDrag.id !== event.pointerId) return;
      const dx=event.clientX-shelfDrag.x, dy=event.clientY-shelfDrag.y;
      if (Math.hypot(dx,dy)>10) shelfDrag.moved=true;
      if (!shelfDrag.moved || shelfItems.length < 2 || reducedMotion.matches) return;
      shelfDrag.offset = Math.abs(dx)>Math.abs(dy) ? Math.max(-1,Math.min(1,dx/333)) : 0;
      placeSleeves(shelfDrag.offset);
    });
    function endShelfDrag(event) {
      if (!shelfDrag || shelfDrag.id !== event.pointerId) return;
      const gesture = shelfDrag; shelfDrag=null;
      const dx=event.clientX-gesture.x, dy=event.clientY-gesture.y;
      if (event.type==="pointerup") {
        if (shelfItems.length>1 && Math.abs(dx)>=52 && Math.abs(dx)>Math.abs(dy)*1.3) {
          chooseSleeve(dx<0 ? 1 : -1,gesture.offset);
          return;
        }
        if (!gesture.moved && gesture.side!==null && Math.hypot(dx,dy)<=10) {
          chooseSleeve(gesture.side);
          return;
        }
      }
      placeSleeves(0,true);
    }
    for (const type of ["pointerup","pointercancel","lostpointercapture"]) shelf.addEventListener(type,endShelfDrag);
    shelf.addEventListener("keydown",event=>{
      if (event.key==="ArrowRight" || event.key==="ArrowLeft") {
        event.preventDefault();
        if (shelfItems.length>1) chooseSleeve(event.key==="ArrowRight"?1:-1);
      }
    });

    async function refreshLibrary(force = false) {
      force=force===true;
      if (refreshing) return refreshing;
      clearTimeout(refreshTimer); refreshTimer=null;
      const epoch=++libraryEpoch, controller = new AbortController(); refreshAbort = controller;
      const profileRevision=bridge.getProfile ? bridge.getProfile().revision : null;
      const timeout=setTimeout(()=>controller.abort(),15000);
      let needsRender=!items.length || !!loadError || force;
      loading=true; loadError=""; if(!items.length) render();
      if(force && !selected)renderQuickLinks();
      refreshing=(async()=>{
        try {
          if(force && bridge.getProfile) {
            const refreshResponse=await fetch("/api/crate/refresh",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({profile_epoch:libraryProfileEpoch||bridge.getProfile().epoch}),signal:controller.signal});
            const refreshed=await refreshResponse.json();
            if(controller.signal.aborted || epoch!==libraryEpoch || mode!=="explore")return;
            if(refreshResponse.status===409 && refreshed.code==="profile_changed") {bridge.acceptProfile(refreshed,profileRevision);invalidateProfile();return;}
            if(!refreshResponse.ok)throw new Error(refreshed.error||"Spotify playlists could not be refreshed. Please try again.");
            if(!acceptLibraryProfile(refreshed,profileRevision) || epoch!==libraryEpoch)return;
          }
          const response=await fetch("/api/crate",{cache:"no-store",signal:controller.signal});
          if(epoch!==libraryEpoch || mode!=="explore") return;
          if(response.status===401 || response.status===403) {
            items=[]; libraryFingerprint=""; if(selected) backToBrowser(true);
            throw new Error("Open Settings to sign in as the owner, then browse the shared collection.");
          }
          if(!response.ok) throw new Error("The collection couldn't be refreshed. Please try again.");
          const data=await response.json();
          if(controller.signal.aborted || epoch!==libraryEpoch || mode!=="explore") return;
          if(!acceptLibraryProfile(data,profileRevision) || epoch!==libraryEpoch) return;
          if(bridge.getProfile) libraryProfileEpoch=data.profile_epoch;
          if(!Array.isArray(data.sections)) throw new Error("The collection couldn't be read. Please try again.");
          // A rebuild still carries the last collection. Show it, and check back
          // soon; with nothing to show yet, keep looking rather than ask to connect.
          if (building !== (data.building===true)) needsRender=true;
          building=data.building===true;
          if(building) {refreshTimer=setTimeout(()=>{refreshTimer=null;refreshLibrary();},3000);if(!data.sections.length)return;}
          if(JSON.stringify(personalStatus)!==JSON.stringify(data.made_for_you||null))needsRender=true;
          personalStatus=data.made_for_you||null;
          const next=buildLibraryItems(data), fingerprint=JSON.stringify(next);
          if(fingerprint!==libraryFingerprint) {
            needsRender=true;
            items=next;libraryFingerprint=fingerprint;
            if(selected && !items.some(item=>item.uri===selected.uri)) backToBrowser(true);
            else if(selected) {selected=items.find(item=>item.uri===selected.uri);renderDetailHero();}
          }
        } catch(error) {
          if(epoch===libraryEpoch && mode==="explore") {needsRender=true;building=false;loadError=error.name==="AbortError" ? "The collection took too long to respond. Please try again." : friendlyError(error);}
        } finally {
          clearTimeout(timeout);
          if(epoch===libraryEpoch && refreshAbort===controller) {
            refreshing=null;loading=false;refreshAbort=null;
            if(mode==="explore") { if(!selected && needsRender) render(); if(!refreshTimer) refreshTimer=setTimeout(()=>{refreshTimer=null;refreshLibrary();},30000); }
          }
        }
      })();
      return refreshing;
    }

    function captureCover(source) {
      if(!source || !source.isConnected) return null;
      const surface=source.querySelector(".cover-picture,.search-match-art") || source;
      const rect=surface.getBoundingClientRect();
      const art=surface.querySelector(".cover-art,.cover-fallback");
      if(!art || rect.width<=0 || rect.height<=0) return null;
      const radius=getComputedStyle(surface).borderTopLeftRadius;
      return {rect,radius:radius.endsWith("%") ? parseFloat(radius)/100 : parseFloat(radius)/surface.offsetWidth || 0,art:art.cloneNode(true)};
    }

    function cancelDetailMotion() {
      const motion=detailMotion;detailMotion=null;
      if(!motion) return;
      for(const animation of motion.animations) animation.cancel();
      if(motion.hiddenArt) motion.hiddenArt.style.visibility=motion.visibility;
      if(motion.ghost) motion.ghost.remove();
    }

    function settleDetailMotion(motion) {
      // The same cleanup handles completion, interruptions and account handoff.
      // No cloned account artwork survives a modal close or profile invalidation.
      Promise.all(motion.animations.map(animation=>animation.finished)).then(()=>{
        if(detailMotion===motion) cancelDetailMotion();
      }).catch(()=>{if(detailMotion===motion)cancelDetailMotion();});
    }

    function flyCover(source, target, motion, duration=680) {
      if(!source || !target || !target.animate) return;
      const rect=target.getBoundingClientRect(), viewport=explore.getBoundingClientRect();
      if(!rect.width || !rect.height || !viewport.width) return;
      const scale=explore.clientWidth/viewport.width;
      const ghost=document.createElement("div");ghost.className="detail-cover-flight";ghost.setAttribute("aria-hidden","true");
      ghost.style.left=(rect.left-viewport.left)*scale+"px";ghost.style.top=(rect.top-viewport.top)*scale+"px";
      ghost.style.width=rect.width*scale+"px";ghost.style.height=rect.height*scale+"px";
      ghost.appendChild(source.art);explore.appendChild(ghost);
      motion.ghost=ghost;motion.hiddenArt=target;motion.visibility=target.style.visibility;
      const endRadius=getComputedStyle(target).borderTopLeftRadius;
      const endFraction=endRadius.endsWith("%") ? parseFloat(endRadius)/100 : parseFloat(endRadius)/target.offsetWidth || 0;
      target.style.visibility="hidden";
      motion.animations.push(ghost.animate([
        {transform:`translate(${(source.rect.left-rect.left)*scale}px,${(source.rect.top-rect.top)*scale}px) scale(${source.rect.width/rect.width},${source.rect.height/rect.height})`,borderRadius:source.radius*100+"%"},
        {transform:"translate(0,0) scale(1)",borderRadius:endFraction*100+"%"},
      ],{duration,easing:"cubic-bezier(0.32, 0.72, 0, 1)",fill:"both"}));
    }

    function animateDetailIn(source) {
      cancelDetailMotion();
      if(reducedMotion.matches || !$("detail-art").animate) return;
      const motion={animations:[]};detailMotion=motion;
      flyCover(source,$("detail-art"),motion);
      const drawer=$("detail-drawer"), copy=$("explore-detail").querySelector(".detail-copy"), actions=$("explore-detail").querySelector(".detail-actions");
      // The track list settles below the sleeve as the title comes into view.
      motion.animations.push(drawer.animate([
        {transform:"translateY(18px)",opacity:0},
        {transform:"translateY(0)",opacity:1},
      ],{duration:360,delay:80,easing:"cubic-bezier(0.32, 0.72, 0, 1)",fill:"both"}));
      motion.animations.push(copy.animate([{opacity:0,transform:"translateY(18px)"},{opacity:1,transform:"translateY(0)"}],{duration:480,delay:180,easing:"cubic-bezier(0.16, 1, 0.3, 1)",fill:"both"}));
      motion.animations.push(actions.animate([{opacity:.2},{opacity:1}],{duration:240,fill:"both"}));
      settleDetailMotion(motion);
    }

    function animateDetailOut(source, cover) {
      if(reducedMotion.matches || !source || !cover || !cover.animate) return;
      const target=cover.querySelector(".cover-picture,.search-match-art") || cover;
      const motion={animations:[]};detailMotion=motion;
      flyCover(source,target,motion,540);
      motion.animations.push($("explore-browser").animate([{opacity:0},{opacity:1}],{duration:320,easing:"ease-out",fill:"both"}));
      settleDetailMotion(motion);
    }

    function renderDetailHero() {
      if (!selected) return;
      const album = selected.uri.startsWith("spotify:album:");
      const owned = (selected.sections||[]).includes("vinyls");
      $("detail-art").replaceChildren(artwork(selected));
      $("detail-title").textContent = $("facts-title").textContent = selected.title;
      $("detail-subtitle").textContent = $("facts-subtitle").textContent = selected.subtitle || "";
      $("detail-edition").textContent = selected.edition_note || "";
      $("detail-metadata").textContent = formatAlbumMetadata(selectedMetadata || selected.album_metadata);
      $("detail-reason").textContent = discoveryReason(selected);
      $("detail-play-label").textContent = playPending && !pendingQueue ? "Starting…" : album ? "Play album" : "Play playlist";
      $("detail-queue").hidden = !album;
      $("detail-play").disabled = $("detail-queue").disabled = playPending || selected.playable===false;
      $("detail-add-vinyl").hidden = !album;
      $("detail-add-vinyl").disabled = playPending;
      $("detail-add-vinyl").textContent = owned ? "Remove from Vinyl" : "Add to Vinyl";
      $("remove-title").textContent = selected.title;
      updateHeading();
    }

    function showDetail(item, sourceElement) {
      const source=captureCover(sourceElement);
      cancelDetailMotion();
      stopMapMotion(); pointers.clear(); drag=null; shelfDrag=null;
      clearUndo();
      if (layout==="grid" && libraryView==="browse") gridScrollTop = grid.scrollTop;
      restoreKeyboard = searchKeyboard.isOpen();
      if (libraryView==="search") searchScroll = $("search-matches").scrollTop;
      hideSearchKeyboard(false);
      selected=item;selectedFocusUri=item.uri;selectedMetadata=null;detailPage="overview";
      $("explore-browser").hidden=true;$("explore-detail").hidden=false;
      $("detail-tracks").scrollTop=0;
      renderDetailHero();$("detail-back").focus({preventScroll:true});loadDetail();animateDetailIn(source);
    }

    function clearSelection() {
      cancelDetailMotion();
      requestEpoch++;
      if(detailAbort) detailAbort.abort();detailAbort=null;
      if(playController) playController.abort();playController=null;
      playPending=false;pendingQueue=false;selected=null;selectedMetadata=null;detailPage="overview";
      setPlayDisabled(false);
      $("detail-tracks").replaceChildren();$("detail-art").replaceChildren();
      for(const id of ["detail-title","detail-subtitle","detail-edition","detail-metadata","detail-reason","detail-status",
                      "detail-track-count","facts-title","facts-subtitle","remove-title","remove-status"]) $(id).textContent="";
      $("detail-queue").textContent="Add to queue";
      $("explore-browser").hidden=false;$("explore-detail").hidden=true;
    }

    function backToBrowser(force = false) {
      if(playPending && force!==true) return;
      const source=force===true ? null : captureCover(detailMotion && detailMotion.ghost || $("detail-art"));
      if(force===true) selectedFocusUri=null;
      clearSelection();
      if (restoreKeyboard && libraryView==="search") openSearchKeyboard();
      restoreKeyboard=false;
      render();
      const selector = libraryView==="search" ? ".search-match" : libraryView==="more" ? ".music-row" : ".map-cover,.grid-cover,.shelf-cover";
      const cover=[...document.querySelectorAll(selector)].find(el=>el.dataset.uri===selectedFocusUri);
      restoringCoverFocus=true;
      try {(cover || (libraryView==="more" ? $("explore-surprise") : $("explore-close"))).focus({preventScroll:true});}
      finally {restoringCoverFocus=false;}
      if(force!==true) animateDetailOut(source,cover);
    }

    function showDetailPage(page) {
      cancelDetailMotion();
      detailPage=page;
      updateHeading();
      if (page==="facts") {
        $("detail-scroll").scrollTop=0;
        updateFactsArrow();
      }
      $(page==="confirm" ? "cancel-remove" : page==="overview" ? "detail-info" : "detail-back").focus({preventScroll:true});
    }

    function backOneLevel() {
      if (playPending || vinylController) return;
      if (selected && detailPage!=="overview") showDetailPage(detailPage==="confirm" ? "facts" : "overview");
      else if (selected) backToBrowser();
      else if (libraryView!=="browse") showLibraryPage("browse");
      else close();
    }

    function clearUndo() {
      clearTimeout(undoTimer); undoTimer=null;undoToken=null;
      $("vinyl-undo").hidden=true;
      $("vinyl-undo-copy").textContent="";
    }

    function undoNotice(message,token=null) {
      clearUndo();
      undoToken=token;
      $("vinyl-undo-copy").textContent=message;
      $("vinyl-undo-button").hidden=!token;
      $("vinyl-undo").hidden=false;
      undoTimer=setTimeout(clearUndo,token ? 12000 : 4000);
    }

    async function changeVinyl(restore) {
      if (vinylController || (restore ? !undoToken : !selected || detailPage!=="confirm")) return;
      const profile=bridge.getProfile();
      const controller=new AbortController();
      vinylController=controller;
      const timeout=setTimeout(()=>controller.abort(),12000);
      const params=restore ? {undo_id:undoToken} : {uri:selected.uri};
      const message=restore ? $("vinyl-undo-copy") : $("remove-status");
      if (restore) clearTimeout(undoTimer);
      message.textContent=restore ? "Restoring record…" : "Removing record…";
      for (const id of ["confirm-remove","cancel-remove","vinyl-undo-button","detail-back"]) $(id).disabled=true;
      try {
        const response=await fetch("/api/vinyls/"+(restore?"restore":"remove"),{
          method:"POST",headers:{"Content-Type":"application/json"},signal:controller.signal,
          body:JSON.stringify({...params,profile_epoch:profile.epoch}),
        });
        const data=await response.json();
        if (vinylController!==controller || controller.signal.aborted) return;
        if (response.status===409 && data.code==="profile_changed") {
          bridge.acceptProfile(data,profile.revision); invalidateProfile(); return;
        }
        if (!response.ok) throw new Error(data.error || "Could not update Vinyl. Please try again.");
        if (!acceptLibraryProfile(data,profile.revision) || vinylController!==controller) return;
        if (restore) undoNotice("Restored to Vinyl");
        else {
          backToBrowser(true);
          undoNotice(data.removed ? "Removed from Vinyl" : "Already removed",data.undo_id);
        }
        inventoryChanged();
      } catch (error) {
        if (vinylController!==controller) return;
        const text=error.name==="AbortError" ? "Change not confirmed. Check Vinyl." : friendlyError(error);
        if (restore) undoNotice(text);
        else message.textContent=text;
        if (error.name==="AbortError") inventoryChanged();
      } finally {
        clearTimeout(timeout);
        if (vinylController===controller) {
          vinylController=null;
          for (const id of ["confirm-remove","cancel-remove","vinyl-undo-button","detail-back"]) $(id).disabled=false;
        }
      }
    }

    async function loadDetail() {
      const item=selected, epoch=++requestEpoch; if(!item) return;
      if(item.playable===false) {
        $("detail-tracks").replaceChildren();$("detail-retry").hidden=true;
        $("detail-track-count").textContent="";
        $("detail-status").textContent=item.availability_note || "This album is unavailable on Spotify.";
        return;
      }
      const profileRevision=bridge.getProfile ? bridge.getProfile().revision : null;
      const profileQuery=bridge.getProfile ? "&profile_epoch="+encodeURIComponent(libraryProfileEpoch || "") : "";
      if(detailAbort) detailAbort.abort();
      const controller=new AbortController();detailAbort=controller;
      const timeout=setTimeout(()=>controller.abort(),15000);
      $("detail-tracks").replaceChildren();$("detail-status").textContent="Loading tracks…";$("detail-retry").hidden=true;$("detail-track-count").textContent="";
      try {
        const response=await fetch("/api/library/item?uri="+encodeURIComponent(item.uri)+profileQuery,{cache:"no-store",signal:controller.signal});
        const data=await response.json();
        if(epoch!==requestEpoch || mode!=="explore" || !selected || selected.uri!==item.uri) return;
        if(response.status===409 && data.code==="profile_changed") {
          if(bridge.acceptProfile) bridge.acceptProfile(data,profileRevision);
          invalidateProfile();return;
        }
        if(response.ok && (!acceptLibraryProfile(data,profileRevision) || epoch!==requestEpoch)) return;
        if(!response.ok) throw new Error(response.status===401 ? "Owner sign-in is needed. Open Settings to reconnect." : data.error || "Tracks are unavailable at the moment.");
        selectedMetadata=data.album_metadata || null;
        $("detail-metadata").textContent=formatAlbumMetadata(selectedMetadata);
        const tracks=Array.isArray(data.tracks) ? data.tracks : [];
        $("detail-track-count").textContent=tracks.length ? tracks.length + (tracks.length===1 ? " track" : " tracks") : "";
        if(!playPending) $("detail-status").textContent=data.message || (!tracks.length ? "Play the full collection below." : "");
        $("detail-retry").hidden=data.tracks_status!=="unavailable";
        const currentTrackUri=bridge.getState?.().trackUri;
        $("detail-tracks").replaceChildren(...tracks.slice(0,500).map(track=>{
          const el=button("","detail-track",()=>playSelection(track.uri));
          el.disabled=playPending;
          if (track.uri && track.uri===currentTrackUri) el.setAttribute("aria-current","true");
          el.setAttribute("aria-label",`Play ${track.name}`);
          const number=document.createElement("span"),title=document.createElement("span"),time=document.createElement("span");
          number.textContent=track.number || "♪";title.textContent=track.name;time.textContent=formatTime(track.duration_ms);
          el.append(number,title,time);return el;
        }));
      } catch(error) {
        if(epoch!==requestEpoch || !selected || mode!=="explore") return;
        $("detail-status").textContent=error.name==="AbortError" ? "Tracks took too long to load. You can retry or play the full record." : friendlyError(error);
        $("detail-retry").hidden=false;
      } finally {clearTimeout(timeout);if(detailAbort===controller)detailAbort=null;}
    }

    async function playSelection(trackUri, queue = false) {
      if(playPending || !selected || selected.playable===false) return;
      const item=selected, prior=bridge.getState?.();playPending=true;pendingQueue=queue;
      const epoch=requestEpoch,controller=new AbortController();playController=controller;
      const profileRevision=bridge.getProfile ? bridge.getProfile().revision : null;
      const timeout=setTimeout(()=>controller.abort(),queue ? 45000 : 10000);
      setPlayDisabled(true);renderDetailHero();$("detail-status").textContent=queue ? "Adding the album to your Spotify queue…" : trackUri ? "Starting your selected track…" : "Putting your record on…";
      if(queue) $("detail-queue").textContent="Queueing…";
      try {
        const response=await fetch(queue ? "/api/library/queue" : "/api/library/play",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({uri:item.uri,...(trackUri?{track_uri:trackUri}:{}),...(bridge.getProfile?{profile_epoch:libraryProfileEpoch}:{})}),signal:controller.signal});
        const data=await response.json();
        if(epoch!==requestEpoch || mode!=="explore") return;
        if(response.status===409 && data.code==="profile_changed") {
          if(bridge.acceptProfile) bridge.acceptProfile(data,profileRevision);
          invalidateProfile();return;
        }
        if(response.ok && (!acceptLibraryProfile(data,profileRevision) || epoch!==requestEpoch)) return;
        if(!response.ok) throw new Error(response.status===401 ? "Open Settings to reconnect your owner session." : data.error || "Playback is unavailable. Try choosing Pi Display in Spotify first.");
        if(queue) {
          $("detail-status").textContent = data.status==="partial"
            ? "Added " + data.queued + " of " + data.of + " tracks. Check Spotify before adding again."
            : response.status===202 || data.status==="unconfirmed"
            ? "Queue not confirmed. Check Spotify before adding again."
            : "Album queued · " + data.queued + (data.queued===1 ? " track" : " tracks");
        } else {
          clearTimeout(timeout);
          const confirmed=response.status!==202 && data.status!=="unconfirmed";
          $("detail-status").textContent="Waiting for playback…";
          const started=await bridge.confirmPlayback({item,trackUri,signal:controller.signal,prior,confirmed});
          if (epoch!==requestEpoch || mode!=="explore" || controller.signal.aborted) return;
          if (!started) {
            $("detail-status").textContent="Playback not confirmed. Check Spotify.";
            return;
          }
          // Keep the selected sleeve on screen until the player has received
          // its artwork. The bridge flies it straight onto the playback disc.
          const source=captureCover(detailMotion && detailMotion.ghost || $("detail-art"));
          cancelDetailMotion();
          await bridge.onPlayed({item,trackUri,source,signal:controller.signal});
          if(epoch===requestEpoch && mode==="explore" && !controller.signal.aborted) {
            playPending=false;close(false);
          }
        }
      } catch(error) {
        if(epoch===requestEpoch && mode==="explore") $("detail-status").textContent=error.name==="AbortError" ? queue ? "No confirmation yet. Check the queue in Spotify before adding this album again." : "No confirmation from the player yet. Check playback before trying again." : friendlyError(error);
      } finally {
        clearTimeout(timeout);
        if(playController===controller) {playController=null;playPending=false;pendingQueue=false;setPlayDisabled(false);renderDetailHero();$("detail-queue").textContent="Add to queue";}
      }
    }

    function setPlayDisabled(disabled) {
      $("detail-play").disabled=disabled || !!(selected && selected.playable===false);
      $("detail-queue").disabled=$("detail-play").disabled;
      $("detail-back").disabled=$("detail-info").disabled=$("detail-retry").disabled=disabled;
      $("detail-tracks").querySelectorAll("button").forEach(el=>el.disabled=disabled);
    }

    function formatTime(ms) {const sec=Math.max(0,Math.floor((Number(ms)||0)/1000));return Math.floor(sec/60)+":"+String(sec%60).padStart(2,"0");}

    function updateControls() {
      if (mode!=="controls") return;
      const state=bridge.getState();
      const art=$("controls-art"), key=state.trackId ? state.trackId+"|"+state.artUrl : "idle";
      if (art.dataset.key!==key) {
        art.dataset.key=key;
        art.replaceChildren(state.trackId ? artwork({image:state.artUrl,title:state.albumName || state.trackName}) : glyph("library"));
      }
      controls.querySelector(".controls-shell").classList.toggle("no-track", !state.trackId);
      $("controls-title").textContent=state.trackId ? state.trackName : "Nothing playing";
      $("controls-artist").textContent=state.trackId ? state.artistName : "Choose a record in Library";
      const play=$("controls-play"), action=!state.stale && (state.isPlaying || state.isBuffering) ? "Pause" : "Play";
      if (play.getAttribute("aria-label")!==action) {
        play.setAttribute("aria-label",action);
        play.replaceChildren(glyph(action.toLowerCase()));
      }
      for (const id of ["controls-play","controls-next","controls-previous","controls-seek"]) {
        $(id).disabled=!state.trackId || controlPending;
      }
      for (const [id,value] of [["volume",state.volume],["brightness",state.brightness]]) {
        const slider=$("controls-"+id);
        if (!sliderHeld(slider.id)) slider.value=Math.round(value);
        paintLevel(slider);
      }
      if (!sliderHeld("controls-seek")) {
        const seek=$("controls-seek");
        seek.value=Math.round((state.position || 0)/Math.max(1,state.durationMs)*1000);
        paintSeek(seek,state.position);
      }
      $("controls-duration").textContent=formatTime(state.durationMs);
    }

    function paintLevel(slider) {
      const text=slider.value+"%";
      slider.style.setProperty("--p",text);
      slider.setAttribute("aria-valuetext",text);
      $(slider.id+"-value").textContent=text;
    }

    function paintSeek(slider,position) {
      slider.style.setProperty("--p",Number(slider.value)/10+"%");
      const text=formatTime(position);
      slider.setAttribute("aria-valuetext",text);
      $("controls-position").textContent=text;
    }

    // Only a deliberate horizontal movement changes levels. Native input keeps
    // keyboard and assistive controls, while the wrapper catches actual touches
    // before the browser can jump the fader to an arbitrary point on contact.
    const sliderHolds={};
    function sliderHeld(id) {return performance.now()<(sliderHolds[id]||0);}
    function settleSlider(slider) {sliderHolds[slider.id]=performance.now()+1500;}

    function installLevel(name) {
      const slider=$("controls-"+name), target=slider.parentElement;
      let gesture=null;
      function commit() {
        if (mode!=="controls" || slider.disabled) return;
        const value=Number(slider.value);
        if (name==="volume") bridge.setVolume(value);
        else bridge.setBrightness(value);
        paintLevel(slider);
        if (!gesture) settleSlider(slider);
      }
      slider.addEventListener("input",commit);
      target.addEventListener("pointerdown",event=>{
        if (slider.disabled || event.button!==0 || !event.isPrimary) return;
        event.preventDefault();
        target.setPointerCapture(event.pointerId);
        slider.focus({preventScroll:true});
        sliderHolds[slider.id]=Infinity;
        gesture={id:event.pointerId,x:event.clientX,y:event.clientY,start:Number(slider.value),
                 width:target.getBoundingClientRect().width};
      });
      target.addEventListener("pointermove",event=>{
        if (!gesture || event.pointerId!==gesture.id || gesture.vertical) return;
        const dx=event.clientX-gesture.x, dy=event.clientY-gesture.y;
        if (!gesture.dragging) {
          if (Math.hypot(dx,dy)<9) return;
          if (Math.abs(dx)<=Math.abs(dy)*1.25) {gesture.vertical=true;return;}
          gesture.dragging=true;
        }
        const previous=slider.value;
        slider.value=Math.round(gesture.start+dx*100/Math.max(1,gesture.width));
        if (previous!==slider.value) commit();
      });
      function release(event) {
        if (!gesture || gesture.id!==event.pointerId) return;
        gesture=null; settleSlider(slider);
      }
      for (const type of ["pointerup","pointercancel","lostpointercapture"]) target.addEventListener(type,release);
      for (const step of controls.querySelectorAll('[data-level="'+name+'"]')) {
        step.addEventListener("click",()=>{
          if (slider.disabled || gesture) return;
          slider.value=Number(slider.value)+Number(step.dataset.step);
          commit();
        });
      }
    }
    installLevel("volume");
    installLevel("brightness");

    const seek=$("controls-seek");
    seek.addEventListener("pointerdown",()=>{sliderHolds[seek.id]=Infinity;});
    for (const type of ["pointerup","pointercancel","keydown","change","lostpointercapture"]) {
      seek.addEventListener(type,()=>settleSlider(seek));
    }
    seek.addEventListener("input",()=>paintSeek(seek,Number(seek.value)/1000*bridge.getState().durationMs));
    seek.addEventListener("change",()=>bridge.seek(Number(seek.value)/1000*bridge.getState().durationMs));

    async function checkBacklight() {
      const epoch=controlEpoch;
      const row=$("controls-brightness-row"), note=$("controls-brightness-note");
      row.hidden=note.hidden=true;
      $("controls-brightness").disabled=true;
      if (!["127.0.0.1","localhost","[::1]"].includes(location.hostname)) return;
      const controller=new AbortController();
      const timeout=setTimeout(()=>controller.abort(),6000);
      try {
        const response=await fetch("/api/backlight",{signal:controller.signal});
        const data=await response.json();
        if(epoch!==controlEpoch || mode!=="controls")return;
        if (!response.ok) throw new Error("Backlight unavailable");
        if (!data.enabled) return;
        if (!data.available) throw new Error("Backlight unavailable");
        row.hidden=false;
        $("controls-brightness").disabled=false;
      } catch (_) {
        if(epoch===controlEpoch && mode==="controls") {
          note.textContent="Screen brightness isn’t responding.";
          note.hidden=false;
        }
      } finally {clearTimeout(timeout);}
    }

    async function transport(action) {
      if(controlPending)return;
      const focused=document.activeElement;
      controlPending=true;updateControls();$("controls-status").textContent="";
      const epoch=controlEpoch;
      try {
        const ok=await bridge.control(action);
        if(epoch!==controlEpoch || mode!=="controls") return;
        $("controls-status").textContent=ok==="unconfirmed" ? "Playback not confirmed. Check Spotify."
          : ok ? "" : "The player didn’t respond. Please try again.";
      } finally {
        if(epoch===controlEpoch) {
          controlPending=false;updateControls();
          if(document.activeElement===document.body && focused && !focused.disabled) focused.focus({preventScroll:true});
        }
      }
    }

    // Inset the optical edge from the clip, keeping the smallest sleeves whole.
    function lensOptions() {return {width:Math.max(1,map.clientWidth-32),height:Math.max(1,map.clientHeight-32),reduceMotion:reducedMotion.matches};}
    function mapBounds() {
      const xs=mapCovers.map(cover=>cover.point.x*zoom), ys=mapCovers.map(cover=>cover.point.y*zoom);
      return {minX:-Math.max(0,...xs),maxX:-Math.min(0,...xs),minY:-Math.max(0,...ys),maxY:-Math.min(0,...ys)};
    }
    function clampMap() {
      const bounds=mapBounds();
      panX=Math.max(bounds.minX,Math.min(bounds.maxX,panX));panY=Math.max(bounds.minY,Math.min(bounds.maxY,panY));
    }
    function stopMapMotion() {
      if(mapFrame!==null) cancelAnimationFrame(mapFrame);
      mapFrame=null;mapMotion=null;map.classList.remove("dragging");
      for(const cover of mapCovers)cover.el.classList.remove("pressed");
    }
    function resetMap() {stopMapMotion();pointers.clear();drag=null;zoom=1;panX=0;panY=0;positionMap();}
    function positionMap() {
      const options={...lensOptions(),panX,panY,zoom};
      let nearest = null, distance = Infinity;
      for(const cover of mapCovers) {
        const projected=projectLibraryCover(cover.point,options);
        if (!mapMotion && !drag) {
          const d=projected.x*projected.x + projected.y*projected.y;
          if (projected.visible && d<distance) {distance=d;nearest=cover.item;}
        }
        cover.el.style.transform=`translate3d(${projected.x.toFixed(3)}px,${projected.y.toFixed(3)}px,0) scale(${projected.scale.toFixed(4)})`;
        cover.el.style.opacity=projected.visible ? "1" : "0";
        cover.el.style.pointerEvents=projected.visible && projected.scale*144>=56 ? "auto" : "none";
      }
      if (!mapMotion && !drag) $("explore-hint").textContent=nearest
        ? nearest.title+" · "+(nearest.subtitle || discoveryReason(nearest)) : "Drag a record towards the centre";
      $("explore-zoom-out").disabled=zoom<=.6;$("explore-zoom-in").disabled=zoom>=1.5;
    }
    function queueMapFrame() {if(mapFrame===null)mapFrame=requestAnimationFrame(animateMapFrame);}
    function animateMapFrame(time) {
      mapFrame=null;
      if(mode!=="explore" || selected || layout!=="mosaic" || searchKeyboard.isOpen() || document.hidden) {stopMapMotion();return;}
      if(mapMotion) {
        if(mapMotion.kind==="centre") {
          const t=Math.min(1,(time-mapMotion.started)/280),ease=1-Math.pow(1-t,3);
          panX=mapMotion.x*(1-ease);panY=mapMotion.y*(1-ease);zoom=mapMotion.zoom+(1-mapMotion.zoom)*ease;
          if(t>=1)mapMotion=null;
        } else {
          const next=stepLibraryMotion(mapMotion,mapBounds(),(time-mapFrameTime)/1000,30);
          panX=next.x;panY=next.y;mapMotion=next.done ? null : next;
        }
        mapFrameTime=time;movedUntil=time+120;
      }
      positionMap();
      if(mapMotion)queueMapFrame();
    }
    function startMapMotion(vx,vy) {
      if(reducedMotion.matches) {clampMap();positionMap();return;}
      mapFrameTime=performance.now();
      mapMotion={x:panX,y:panY,vx,vy};queueMapFrame();
    }
    function centreMap() {
      stopMapMotion();pointers.clear();drag=null;
      if(reducedMotion.matches) {resetMap();return;}
      mapMotion={kind:"centre",x:panX,y:panY,zoom,started:performance.now()};queueMapFrame();
    }
    function setZoom(value,anchor) {
      stopMapMotion();pointers.clear();drag=null;
      const next=zoomLibraryAt({panX,panY,zoom},value,anchor,lensOptions());
      panX=next.panX;panY=next.panY;zoom=next.zoom;clampMap();positionMap();
    }
    function mapPoint(event) {
      const rect=map.getBoundingClientRect();
      return {x:(event.clientX-rect.left-rect.width/2)*map.clientWidth/rect.width,y:(event.clientY-rect.top-rect.height/2)*map.clientHeight/rect.height};
    }
    function rubberMap(value,min,max) {
      const edge=Math.max(min,Math.min(max,value)),over=value-edge;
      return edge+Math.sign(over)*90*(1-1/(Math.abs(over)/90+1));
    }
    function pointerGeometry() {const a=[...pointers.values()];return a.length>1 ? {x:(a[0].x+a[1].x)/2,y:(a[0].y+a[1].y)/2,d:Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y)} : {...a[0],d:0};}
    function beginMapPointer(event) {
      const interrupted=!!mapMotion && (mapMotion.kind==="centre" || Math.hypot(mapMotion.vx,mapMotion.vy)>=30);
      if (!interrupted && !pointers.size) movedUntil=0;
      stopMapMotion();
      pointers.set(event.pointerId,mapPoint(event));const g=pointerGeometry();
      const cover=event.target.closest(".map-cover");
      drag={...g,panX,panY,zoom,moved:pointers.size>1 || interrupted,pinched:pointers.size>1,uri:cover && cover.dataset.uri,vx:0,vy:0,lastX:panX,lastY:panY,lastTime:performance.now()};
      if(cover && !drag.moved)cover.classList.add("pressed");
      map.setPointerCapture(event.pointerId);event.preventDefault();
    }
    function moveMapPointer(event) {
      if(!pointers.has(event.pointerId)||!drag)return;
      pointers.set(event.pointerId,mapPoint(event));const g=pointerGeometry();
      if(Math.hypot(g.x-drag.x,g.y-drag.y)>7 || (g.d && Math.abs(g.d-drag.d)>7))drag.moved=true;
      if(!drag.moved)return;
      panX=drag.panX+g.x-drag.x;panY=drag.panY+g.y-drag.y;
      if(g.d && drag.d) {
        const next=zoomLibraryAt(drag,drag.zoom*g.d/drag.d,{x:drag.x,y:drag.y},lensOptions());
        const before=unprojectLibraryPoint(drag,lensOptions()),after=unprojectLibraryPoint(g,lensOptions());
        zoom=next.zoom;panX=next.panX+after.x-before.x;panY=next.panY+after.y-before.y;
      }
      const bounds=mapBounds();panX=rubberMap(panX,bounds.minX,bounds.maxX);panY=rubberMap(panY,bounds.minY,bounds.maxY);
      const now=performance.now(), dt=(now-drag.lastTime)/1000;
      if(dt>0) {
        const weight=1-Math.exp(-dt*35);
        drag.vx+=(Math.max(-1800,Math.min(1800,(panX-drag.lastX)/dt))-drag.vx)*weight;
        drag.vy+=(Math.max(-1800,Math.min(1800,(panY-drag.lastY)/dt))-drag.vy)*weight;
      }
      drag.lastX=panX;drag.lastY=panY;drag.lastTime=now;
      for(const cover of mapCovers)cover.el.classList.remove("pressed");
      movedUntil=now+400;map.classList.add("dragging");queueMapFrame();
    }
    function endMapPointer(event) {
      if(!pointers.has(event.pointerId))return;
      const ended=drag,wasDrag=drag && drag.moved,tapUri=drag && drag.uri;
      const cancelled=event.type!=="pointerup";
      if(cancelled) {pointers.clear();drag=null;stopMapMotion();clampMap();positionMap();movedUntil=performance.now()+400;return;}
      pointers.delete(event.pointerId);if(wasDrag)movedUntil=performance.now()+400;
      if(pointers.size) {const g=pointerGeometry();drag={...g,panX,panY,zoom,moved:true,pinched:true,vx:0,vy:0,lastX:panX,lastY:panY,lastTime:performance.now()};}
      else {
        drag=null;map.classList.remove("dragging");
        for(const cover of mapCovers)cover.el.classList.remove("pressed");
        if(wasDrag) {
          const recent=ended && !ended.pinched && performance.now()-ended.lastTime<90;
          startMapMotion(recent ? ended.vx : 0,recent ? ended.vy : 0);
        }
        if(event.type==="pointerup" && !wasDrag && tapUri && performance.now()>=movedUntil) {
          const item=items.find(record=>record.uri===tapUri);if(item){movedUntil=performance.now()+400;showDetail(item,mapCovers.find(cover=>cover.item.uri===tapUri)?.el);}
        }
      }
    }
    map.addEventListener("pointerdown",beginMapPointer);map.addEventListener("pointermove",moveMapPointer);
    map.addEventListener("pointerup",endMapPointer);map.addEventListener("pointercancel",endMapPointer);map.addEventListener("lostpointercapture",endMapPointer);
    map.addEventListener("wheel",event=>{event.preventDefault();setZoom(zoom-event.deltaY*.001,mapPoint(event));},{passive:false});
    $("explore-zoom-in").addEventListener("click",()=>setZoom(zoom+.15));$("explore-zoom-out").addEventListener("click",()=>setZoom(zoom-.15));$("explore-recenter").addEventListener("click",centreMap);
    document.addEventListener("visibilitychange",()=>{if(document.hidden) {stopMapMotion();pointers.clear();drag=null;clampMap();positionMap();}});
    reducedMotion.addEventListener("change",()=>{cancelDetailMotion();stopMapMotion();pointers.clear();drag=null;clampMap();positionMap();});
    function updateGridArrows() {
      const end=grid.scrollHeight-grid.clientHeight;
      $("grid-up").hidden=$("grid-down").hidden=grid.hidden || end<=1;
      $("grid-up").disabled=grid.scrollTop<=1;
      $("grid-down").disabled=grid.scrollTop>=end-1;
    }
    function updateFactsArrow() {
      const facts=$("detail-scroll");
      $("facts-more").hidden=facts.scrollHeight-facts.clientHeight-facts.scrollTop<=1;
    }
    const facts=$("detail-scroll");
    new ResizeObserver(updateFactsArrow).observe(facts);
    facts.addEventListener("scroll",updateFactsArrow,{passive:true});
    $("facts-more").addEventListener("click",()=>{
      facts.scrollBy({top:facts.clientHeight-48,behavior:reducedMotion.matches?"instant":"smooth"});
    });
    for (const [id,dir] of [["grid-up",-1],["grid-down",1]]) {
      $(id).addEventListener("click",()=>{
        const pair=(grid.children[3].offsetTop-grid.children[0].offsetTop)*2;
        grid.scrollBy({top:dir*pair,behavior:reducedMotion.matches?"instant":"smooth"});
      });
    }
    grid.addEventListener("scroll",()=>{
      if (mode==="explore" && layout==="grid" && !selected && libraryView==="browse") {
        gridScrollTop=grid.scrollTop;
        updateGridArrows();
      }
    },{passive:true});
    $("search-matches").addEventListener("scroll",()=>{
      if (mode==="explore" && libraryView==="search" && !selected) searchScroll=$("search-matches").scrollTop;
    },{passive:true});
    $("explore-other-sections").parentElement.addEventListener("scroll",event=>{
      if (mode==="explore" && libraryView==="more" && !selected) moreScroll=event.currentTarget.scrollTop;
    },{passive:true});
    $("explore-find").addEventListener("click",()=>showLibraryPage("search"));
    $("explore-search").addEventListener("input",()=>{
      searchScroll=0;
      $("explore-search-clear").hidden=!$("explore-search").value;
      renderSearchMatches(results());
    });
    $("explore-search-clear").addEventListener("click",()=>{
      $("explore-search").value="";
      $("explore-search-clear").hidden=true;
      openSearchKeyboard();
    });
    $("explore-search").addEventListener("click",()=>{if (!searchKeyboard.isOpen()) openSearchKeyboard();});
    $("explore-search").addEventListener("keydown",event=>{
      if(event.key==="Enter") {event.preventDefault();if(searchKeyboard.isOpen())hideSearchKeyboard(true);else openSearchKeyboard();}
    });
    $("explore-tabs").addEventListener("click",event=>{
      const chip=event.target.closest("[data-section]");
      if (chip) chooseSection(chip.dataset.section);
    });
    $("explore-more").addEventListener("click",()=>showLibraryPage("more"));
    for (const el of $("explore-collections").querySelectorAll("[data-layout]")) {
      el.addEventListener("click",()=>{
        layout=el.dataset.layout;
        try {localStorage.recordBrowserLayout=layout;} catch (_) {}
        showLibraryPage("browse");
      });
    }
    $("explore-prev").addEventListener("click",()=>{page--;resetMap();render();});
    $("explore-next").addEventListener("click",()=>{page++;resetMap();render();});
    $("explore-surprise").addEventListener("click",()=>{
      const choices=results().filter(item=>item.playable!==false);
      if(choices.length)showDetail(choices[Math.floor(Math.random()*choices.length)]);
    });
    $("personal-refresh").addEventListener("click",()=>refreshLibrary(true));
    $("explore-retry").addEventListener("click",()=>refreshLibrary(section==="made_for_you" && !loadError));
    $("detail-retry").addEventListener("click",()=>{if (!playPending) loadDetail();});
    $("detail-back").addEventListener("click",backOneLevel);
    $("detail-play").addEventListener("click",()=>playSelection());
    $("detail-queue").addEventListener("click",()=>playSelection(undefined,true));
    $("detail-info").addEventListener("click",()=>showDetailPage("facts"));
    $("explore-add-vinyl").addEventListener("click",()=>{
      cancelDetailMotion();stopMapMotion();collectionEditor.open({source:"library"});
    });
    $("detail-add-vinyl").addEventListener("click",()=>{
      if (!selected || playPending) return;
      if (selected.sections.includes("vinyls")) showDetailPage("confirm");
      else collectionEditor.open({source:"detail",item:selected});
    });
    $("cancel-remove").addEventListener("click",()=>showDetailPage("facts"));
    $("confirm-remove").addEventListener("click",()=>changeVinyl(false));
    $("vinyl-undo-button").addEventListener("click",()=>changeVinyl(true));
    $("explore-close").addEventListener("click",()=>close());
    $("controls-close").addEventListener("click",()=>close());
    // On success this whole page is closed to make room for the radio.
    $("controls-radio")?.addEventListener("click",async event=>{
      const button=event.currentTarget, status=$("controls-status");
      button.disabled=true;status.textContent="Tuning in…";
      let ok=false;
      try { ok=(await fetch("/api/radio/start",{method:"POST"})).ok; } catch {}
      if(ok) await new Promise(resolve=>setTimeout(resolve,15000));
      button.disabled=false;status.textContent="The radio didn’t start. Please try again.";
    });
    $("controls-play").addEventListener("click",()=>transport("play-pause"));
    $("controls-next").addEventListener("click",()=>transport("next"));
    $("controls-previous").addEventListener("click",()=>transport("previous"));
    for (const dock of document.querySelectorAll(".music-dock")) {
      dock.addEventListener("click",event=>{
        event.stopPropagation();
        const destination=event.target.closest("[data-music]")?.dataset.music;
        if (!destination) return;
        if (destination==="tracks") {
          if (mode) close(false);
          bridge.openTracks();
        } else if (destination==="controls") show("controls");
        else if (mode!=="explore") show("explore");
        else if (!playPending && !vinylController) {
          if (selected) {clearSelection();restoreKeyboard=false;}
          showLibraryPage("browse");
        }
      });
    }
    for(const modal of [explore,controls]) {
      modal.addEventListener("pointerdown",event=>{bridge.activity();event.stopPropagation();});
      modal.addEventListener("wheel",()=>bridge.activity(),{passive:true});
      modal.addEventListener("keydown",event=>{
        bridge.activity();event.stopPropagation();
        if(event.key==="Escape") {
          event.preventDefault();
          if(searchKeyboard.isOpen())hideSearchKeyboard(true);
          else if (mode==="explore") backOneLevel();
          else close();
          return;
        }
        if(event.key!=="Tab")return;
        const focusable=[...modal.querySelectorAll("button:not(:disabled),a,input:not(:disabled),summary,[tabindex]")].filter(el=>el.tabIndex>=0 && !el.closest("[hidden],[inert]") && el.offsetParent!==null);
        const first=focusable[0],last=focusable[focusable.length-1];
        if(!first)return;
        if(event.shiftKey && document.activeElement===first){event.preventDefault();last.focus();}
        else if(!event.shiftKey && document.activeElement===last){event.preventDefault();first.focus();}
      });
    }
    // The player's inactivity timeout; a play or queue request finishes first.
    function closeIfIdle() {
      if(mode && !playPending && !controlPending && !vinylController && !collectionEditor.isPending())close(false);
    }
    return {openRecords:()=>show("explore"),openControls:()=>show("controls"),close,closeIfIdle,isOpen,invalidateProfile};
  };
})(typeof window !== "undefined" ? window : null);
