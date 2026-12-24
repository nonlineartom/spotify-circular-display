// Closing the last window ends Chromium; spotify-radio.service then starts the
// Spotify kiosk again.
chrome.runtime.onMessage.addListener((message) => {
  if (message !== "exit") return;
  chrome.windows.getAll().then((all) => all.forEach(({ id }) => chrome.windows.remove(id)));
});

// Chromium's own error page cannot carry the exit button, so replace it.
chrome.webNavigation.onErrorOccurred.addListener(({ frameId, tabId, url, error }) => {
  if (frameId !== 0 || !url.startsWith("https://") || error === "net::ERR_ABORTED") return;
  chrome.tabs.update(tabId, {
    url: `${chrome.runtime.getURL("offline.html")}#${encodeURIComponent(url)}`,
  });
});
