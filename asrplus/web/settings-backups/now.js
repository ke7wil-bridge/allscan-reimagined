'use strict';
// "Back up now" for this node's settings backup and full backup. The root helper
// decides everything again; this only asks, then shows plain-English progress.
(() => {
  const buttons = [...document.querySelectorAll('button[data-now-target]')];
  if (!buttons.length) return;
  const SHOWN = {queued: 'Waiting for the backup to start…', running: 'A backup is running…',
    saved: 'Done. The backup was saved.', ok: 'Done. The backup was saved.', failed: 'The backup failed.'};
  const WAIT_MS = 5000;
  const TRIES = 36;
  async function call(action, target) {
    const response = await fetch('api.php', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'},
      body: JSON.stringify({action, target})});
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || 'Back up now is unavailable.');
    return data;
  }
  const pause = () => new Promise(resolve => { setTimeout(resolve, WAIT_MS); });
  async function follow(target, before, out) {
    for (let attempt = 0; attempt < TRIES; attempt += 1) {
      await pause();
      const {status} = await call('backupNowStatus', target);
      const fresh = status.checkedUtc !== before;
      const done = fresh && ['saved', 'ok', 'failed'].includes(status.state);
      out.textContent = done ? `${SHOWN[status.state]} ${status.checkedLocal || ''}`.trim()
        : (SHOWN[status.state] || 'Waiting for the backup to start…');
      if (done) return;
    }
    out.textContent = 'Still working. Check back here in a few minutes.';
  }
  buttons.forEach(button => {
    const target = button.dataset.nowTarget;
    const row = button.closest('p');
    const out = document.getElementById(`now-${target}-notice`);
    call('backupNowStatus', target).then(({enabled}) => { row.hidden = enabled !== true; }).catch(() => {});
    button.addEventListener('click', async () => {
      button.disabled = true;
      out.textContent = 'Asking this node to back up…';
      try {
        const before = (await call('backupNowStatus', target)).status.checkedUtc;
        out.textContent = (await call('backupNow', target)).message;
        await follow(target, before, out);
      } catch (error) {
        out.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  });
})();
