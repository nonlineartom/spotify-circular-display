// The display's server keeps the chosen playlist and the song ratings.
async function server(port, path, body) {
  const response = await fetch(`http://127.0.0.1:${Number(port)}/api/radio/${path}`, {
    ...(body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

// Closing the last window ends Chromium; spotify-radio.service then starts the
// Spotify kiosk again.
chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  if (message === "exit") {
    chrome.windows.getAll().then((all) => all.forEach(({ id }) => chrome.windows.remove(id)));
  } else if (message.playlist) {
    server(message.port, "playlist", { playlist_url: message.playlist }).then(() => reply(true), () => reply(false));
    return true;  // reply later
  } else if (message.rate) {
    server(message.port, "ratings", message.rate).then(() => reply(true), () => reply(false));
    return true;
  } else if (message.ratings) {
    server(message.port, "ratings").then(reply, () => reply(null));
    return true;
  }
});

// Chromium's own error page cannot carry the exit button, so replace it.
chrome.webNavigation.onErrorOccurred.addListener(({ frameId, tabId, url, error }) => {
  if (frameId !== 0 || !url.startsWith("https://") || error === "net::ERR_ABORTED") return;
  chrome.tabs.update(tabId, {
    url: `${chrome.runtime.getURL("offline.html")}#${encodeURIComponent(url)}`,
  });
});
