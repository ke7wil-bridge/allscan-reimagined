'use strict';
// Restore ASRPlus/ASR settings from a full (restic) backup. Per node, on this node's own page.
// The root helper decides and checks everything again; this only asks and explains.
(() => {
  const section = document.getElementById('full-restore');
  if (!section) return;
  const notice = document.getElementById('full-restore-notice');
  const names = document.getElementById('full-restore-names');
  const pickRow = document.getElementById('full-restore-pick-row');
  const pick = document.getElementById('full-restore-pick');
  const buttons = [...section.querySelectorAll('button')];
  async function call(body) {
    const response = await fetch('api.php', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'}, body: JSON.stringify(body)});
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || 'Full backup restore is unavailable.');
    return data;
  }
  async function busy(task) {
    buttons.forEach(button => { button.disabled = true; });
    try {
      await task();
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      buttons.forEach(button => { button.disabled = false; });
    }
  }
  function fill(list) {
    pick.replaceChildren();
    list.forEach(item => pick.add(new Option(item.label, item.id)));
    pickRow.hidden = list.length === 0;
    notice.textContent = list.length ? `${list.length} full backup${list.length === 1 ? '' : 's'} found (node local time).`
      : 'No full backups were found at the destination yet.';
  }
  function listNames(changed) {
    names.replaceChildren();
    (Array.isArray(changed) ? changed : []).forEach(name => names.append(Object.assign(document.createElement('li'), {textContent: name})));
  }
  document.getElementById('full-restore-list').addEventListener('click', () => busy(async () => {
    notice.textContent = 'Looking at the backup destination…';
    names.replaceChildren();
    fill((await call({action: 'fullSnapshots'})).snapshots);
  }));
  document.getElementById('full-restore-check').addEventListener('click', () => busy(async () => {
    notice.textContent = 'Checking this backup. Nothing is changed…';
    const data = await call({action: 'fullRestoreCheck', snapshot: pick.value});
    notice.textContent = data.message;
    listNames(data.changed);
  }));
  document.getElementById('full-restore-go').addEventListener('click', () => busy(async () => {
    const when = pick.selectedOptions[0] ? pick.selectedOptions[0].text : 'this backup';
    if (!window.confirm(`Restore this node's ASRPlus and ASR settings from the full backup of ${when}? Only settings are restored, never the rest of the system. A safety snapshot of the current settings is saved first, and everything is put back if the restore fails.`)) return;
    notice.textContent = 'Restoring settings…';
    const data = await call({action: 'fullRestoreApply', snapshot: pick.value, confirm: true});
    notice.textContent = data.message;
    names.replaceChildren();
  }));
  // Shown only once full backups have been set up here and restic is installed.
  call({action: 'full'}).then(data => {
    const place = data.full || {};
    section.hidden = !(['folder', 'sftp', 's3', 'rclone'].includes(place.type) && data.tools && data.tools.restic);
  }).catch(() => {});
})();
