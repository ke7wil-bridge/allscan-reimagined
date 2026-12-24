'use strict';
// Full backups (restic): per node, on this node's own page. Secrets are write-only.
(() => {
  const toggle = document.getElementById('full-on');
  const form = document.getElementById('full-form');
  if (!toggle || !form) return;
  const status = document.getElementById('full-status');
  const statusText = document.getElementById('full-status-text');
  const tools = document.getElementById('full-tools');
  const notice = document.getElementById('backup-notice');
  const kind = document.getElementById('full-type');
  const hour = document.getElementById('f-hour');
  const field = id => document.getElementById(id);
  const STATES = ['off', 'notinstalled', 'waiting', 'running', 'ok', 'failed'];
  const LABEL = {off: 'Off', notinstalled: 'restic missing', waiting: 'Waiting', running: 'Running', ok: 'Saved', failed: 'Failed'};
  for (let value = 0; value < 24; value += 1) hour.add(new Option(`${String(value).padStart(2, '0')}:00`, String(value)));
  async function call(body, method = 'POST') {
    const options = {method, credentials: 'same-origin', cache: 'no-store'};
    if (body) {
      options.headers = {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'};
      options.body = JSON.stringify(body);
    }
    const data = await (await fetch('api.php', options)).json();
    if (!data.ok) throw new Error(data.error || 'Full backup settings are unavailable.');
    return data;
  }
  function showKind() {
    form.querySelectorAll('fieldset[data-kind]').forEach(set => { set.hidden = set.dataset.kind !== kind.value; });
  }
  function describe(info) {
    const value = info && typeof info === 'object' ? info : {state: 'off'};
    const state = STATES.includes(value.state) ? value.state : 'off';
    const when = value.lastOkLocal ? ` Last full backup: ${value.lastOkLocal}.` : '';
    const checked = value.checkedLocal ? ` Checked: ${value.checkedLocal}.` : '';
    return {state, text: `${value.message || 'Full backups are off.'}${when}${checked}`};
  }
  function render(data) {
    const place = data.full || {enabled: false};
    const shown = describe(data.fullStatus);
    status.className = `upload-status is-${shown.state}`;
    statusText.textContent = shown.text;
    const have = data.tools || {};
    tools.textContent = have.restic ? 'restic is installed on this node.'
      : 'restic is not installed on this node. Ask your administrator to install it (for example: apt install restic). ASRPlus never installs it for you.';
    if (place.type === 'rclone') tools.textContent += have.rclone ? ' rclone is installed.' : ' rclone is not installed.';
    toggle.checked = place.enabled === true;
    toggle.disabled = false;
    if (['folder', 'sftp', 's3', 'smb', 'nfs', 'rclone'].includes(place.type)) kind.value = place.type;
    hour.value = String(Number.isInteger(place.hour) ? place.hour : 4);
    const keep = place.keep || {last: 3, daily: 7, weekly: 4};
    field('f-last').value = String(keep.last);
    field('f-daily').value = String(keep.daily);
    field('f-weekly').value = String(keep.weekly);
    field('f-path').value = place.type === 'folder' ? (place.path || '') : '';
    field('f-removable').checked = place.removable === true;
    field('f-host').value = place.host || '';
    field('f-port').value = String(place.port || 22);
    field('f-user').value = place.user || '';
    field('f-directory').value = place.directory || '';
    field('f-public-key').value = place.publicKey || 'Save to create this node\'s key.';
    field('f-endpoint').value = place.endpoint || '';
    field('f-region').value = place.region || '';
    field('f-bucket').value = place.bucket || '';
    field('f-prefix').value = place.prefix || '';
    field('f-access').value = '';
    field('f-access').placeholder = place.accessKeyHint ? `Saved (${place.accessKeyHint}); leave blank to keep` : '';
    field('f-secret').value = '';
    field('f-secret').placeholder = place.secretSaved ? 'Saved; leave blank to keep' : '';
    field('f-shost').value = place.type === 'smb' ? (place.host || '') : '';
    field('f-sshare').value = place.share || '';
    field('f-spath').value = place.type === 'smb' ? (place.path || '') : '';
    field('f-suser').value = place.type === 'smb' ? (place.user || '') : '';
    field('f-spass').value = '';
    field('f-spass').placeholder = place.passwordSaved ? 'Saved; leave blank to keep' : '';
    field('f-sdomain').value = place.domain || '';
    field('f-sver').value = place.smbVersion || '3.0';
    field('f-nhost').value = place.type === 'nfs' ? (place.host || '') : '';
    field('f-nexport').value = place.export || '';
    field('f-npath').value = place.type === 'nfs' ? (place.path || '') : '';
    field('f-remote').value = place.remote || '';
    field('f-rpath').value = place.type === 'rclone' ? (place.path || '') : '';
    form.hidden = !toggle.checked;
    showKind();
  }
  function settings() {
    const value = {enabled: true, type: kind.value, hour: Number(hour.value),
      keep: {last: Number(field('f-last').value), daily: Number(field('f-daily').value), weekly: Number(field('f-weekly').value)}};
    if (kind.value === 'folder') Object.assign(value, {path: field('f-path').value.trim(), removable: field('f-removable').checked});
    if (kind.value === 'sftp') Object.assign(value, {host: field('f-host').value.trim(), port: Number(field('f-port').value),
      user: field('f-user').value.trim(), directory: field('f-directory').value.trim()});
    if (kind.value === 's3') Object.assign(value, {endpoint: field('f-endpoint').value.trim(), region: field('f-region').value.trim(),
      bucket: field('f-bucket').value.trim(), prefix: field('f-prefix').value.trim(),
      accessKey: field('f-access').value.trim(), secretKey: field('f-secret').value});
    if (kind.value === 'rclone') Object.assign(value, {remote: field('f-remote').value.trim(), path: field('f-rpath').value.trim()});
    if (kind.value === 'smb') Object.assign(value, {host: field('f-shost').value.trim(), share: field('f-sshare').value.trim(),
      path: field('f-spath').value.trim(), user: field('f-suser').value.trim(), password: field('f-spass').value,
      domain: field('f-sdomain').value.trim(), smbVersion: field('f-sver').value});
    if (kind.value === 'nfs') Object.assign(value, {host: field('f-nhost').value.trim(), export: field('f-nexport').value.trim(),
      path: field('f-npath').value.trim()});
    return value;
  }
  async function run(body) {
    form.querySelectorAll('button, input, select').forEach(input => { input.disabled = true; });
    toggle.disabled = true;
    try {
      const data = await call(body);
      render(data);
      notice.textContent = data.message || '';
    } catch (error) {
      notice.textContent = error.message;
      toggle.disabled = false;
    } finally {
      form.querySelectorAll('button, input, select').forEach(input => { input.disabled = false; });
    }
  }
  // The master's per-node light. Shown only when some node has full backups on.
  function renderNodes(data) {
    const wrap = document.getElementById('full-nodes-wrap');
    const rows = document.getElementById('full-nodes').tBodies[0];
    rows.replaceChildren();
    const nodes = Array.isArray(data.nodes) ? data.nodes : [];
    wrap.hidden = !nodes.some(node => node.full && node.full.enabled === true);
    nodes.forEach(node => {
      const info = describe(node.full);
      const row = rows.insertRow();
      row.insertCell().textContent = `${node.label} (${node.node})${node.controller ? ' · Master' : ''}`;
      const label = document.createElement('span');
      label.className = `upload-status is-${info.state}`;
      const light = document.createElement('span');
      light.className = 'upload-light';
      light.setAttribute('aria-hidden', 'true');
      label.append(light, document.createTextNode(LABEL[info.state] + (node.full && node.full.lastOkLocal ? ` · ${node.full.lastOkLocal}` : '')));
      if (node.full && node.full.message) label.title = node.full.message;
      row.insertCell().append(label);
    });
  }
  kind.addEventListener('change', showKind);
  toggle.addEventListener('change', () => {
    if (toggle.checked) { form.hidden = false; showKind(); return; }
    form.hidden = true;
    void run({action: 'fullSave', full: {enabled: false}});
  });
  form.addEventListener('submit', event => { event.preventDefault(); void run({action: 'fullSave', full: settings()}); });
  field('full-test').addEventListener('click', () => {
    notice.textContent = 'Testing the backup location…';
    void run({action: 'fullTest'});
  });
  call({action: 'full'}).then(render).catch(error => { statusText.textContent = error.message; });
  call(null, 'GET').then(renderNodes).catch(() => {});
})();
