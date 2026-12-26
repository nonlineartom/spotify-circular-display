'use strict';
// Settings is intentionally independent of the new interface.
document.getElementById('change-interface').addEventListener('click', async function () {
  this.disabled = true;
  const status = document.getElementById('interface-status');
  try {
    const r = await fetch('/api/longplay/display', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ player: this.dataset.player }),
      signal: AbortSignal.timeout(5000),
    });
    if (!r.ok) throw new Error();
    location.replace('/');
  } catch {
    status.textContent = 'Could not confirm the change. Reopen settings to check.';
    status.hidden = false;
    this.disabled = false;
  }
});
