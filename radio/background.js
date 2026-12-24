// Closing the last window ends Chromium; spotify-radio.service then starts the
// Spotify kiosk again.
chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  if (message === "exit") {
    chrome.windows.getAll().then((all) => all.forEach(({ id }) => chrome.windows.remove(id)));
  } else if (message.playlist) {
    // The display's server keeps the choice for next time.
    fetch(`http://127.0.0.1:${Number(message.port)}/api/radio/playlist`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ playlist_url: message.playlist }),
      signal: AbortSignal.timeout(8000),
    }).then((response) => reply(response.ok), () => reply(false));
    return true;  // reply later
  }
});

// Chromium's own error page cannot carry the exit button, so replace it.
chrome.webNavigation.onErrorOccurred.addListener(({ frameId, tabId, url, error }) => {
  if (frameId !== 0 || !url.startsWith("https://") || error === "net::ERR_ABORTED") return;
  chrome.tabs.update(tabId, {
    url: `${chrome.runtime.getURL("offline.html")}#${encodeURIComponent(url)}`,
  });
});
