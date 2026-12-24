'use strict';
(() => {
  const notice = document.getElementById('backup-notice');
  const table = document.getElementById('backup-nodes');
  if (!table) return;
  async function request(body) {
    const options = {credentials: 'same-origin', cache: 'no-store'};
    if (body) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'};
      options.body = JSON.stringify(body);
    }
    const data = await (await fetch('api.php', options)).json();
    if (!data.ok) throw new Error(data.error || 'Backup settings are unavailable.');
    return data;
  }
  const UPLOAD_TEXT = {off: 'Off', waiting: 'Waiting', uploaded: 'Copied', failed: 'Failed'}
  function uploadLabel(upload) {
    const value = upload && typeof upload === 'object' ? upload : {state: 'off'};
    const state = Object.hasOwn(UPLOAD_TEXT, value.state) ? value.state : 'off';
    const label = document.createElement('span');
    label.className = `upload-status is-${state}`;
    const light = document.createElement('span');
    light.className = 'upload-light';
    light.setAttribute('aria-hidden', 'true');
    const when = value.lastUploadLocal ? ` · ${value.lastUploadLocal}` : '';
    label.append(light, document.createTextNode(UPLOAD_TEXT[state] + when));
    if (value.message) label.title = value.message;
    return label;
  }
  function render(data) {
    const rows = table.tBodies[0];
    rows.replaceChildren();
    data.nodes.forEach(node => {
      const row = rows.insertRow();
      row.insertCell().textContent = `${node.label} (${node.node})${node.controller ? ' · Master' : ''}`;
      const toggle = document.createElement('input');
      toggle.type = 'checkbox';
      toggle.checked = node.enabled;
      toggle.setAttribute('aria-label', `Automatic backups on ${node.label}`);
      row.insertCell().append(toggle);
      row.insertCell().textContent = `${String(node.hour).padStart(2, '0')}:00`;
      row.insertCell().textContent = String(node.keep);
      row.insertCell().textContent = node.settings;
      row.insertCell().append(uploadLabel(node.upload));
      const cell = row.insertCell();
      const restore = document.createElement('button');
      restore.type = 'button';
      restore.textContent = 'Restore settings';
      restore.disabled = !node.enabled;
      restore.title = node.enabled ? '' : 'Turn automatic backups on first.';
      cell.append(restore);
      let pick = null;
      if (node.controller && node.enabled && node.copies && node.copies.length) {
        pick = document.createElement('select');
        pick.setAttribute('aria-label', `Backup to restore on ${node.label}`);
        node.copies.forEach(copy => pick.add(new Option(copy.label, copy.id)));
        cell.prepend(pick, ' ');
      }
      restore.addEventListener('click', async () => {
        const which = pick ? `the backup from ${pick.selectedOptions[0].text}` : 'the newest backup';
        if (!window.confirm(`Restore ${node.label} from ${which}? Its current settings will be replaced. A safety copy is saved first, and everything is put back if the restore fails.`)) return;
        table.querySelectorAll('input,button,select').forEach(item => item.disabled = true);
        try {
          const body = {action: 'restore', node: node.id};
          if (pick) body.backup = pick.value;
          const result = await request(body);
          render(result);
          notice.textContent = result.message;
        } catch (error) {
          notice.textContent = error.message;
        } finally {
          table.querySelectorAll('input,button,select').forEach(item => item.disabled = false);
          restore.disabled = !node.enabled;
        }
      });
      toggle.addEventListener('change', async () => {
        table.querySelectorAll('input').forEach(input => input.disabled = true);
        try {
          const result = await request({action: 'save', node: node.id, enabled: toggle.checked});
          render(result);
          notice.textContent = result.message;
        } catch (error) {
          toggle.checked = node.enabled;
          notice.textContent = error.message;
        } finally {
          table.querySelectorAll('input').forEach(input => input.disabled = false);
        }
      });
    });
  }
  const verifyButton = document.getElementById('backup-verify');
  if (verifyButton) verifyButton.addEventListener('click', async () => {
    verifyButton.disabled = true;
    try {
      const result = await request({action: 'verify'});
      render(result);
      notice.textContent = result.message;
      const light = document.getElementById('backup-verify-light');
      if (light) light.textContent = result.message;
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      verifyButton.disabled = false;
    }
  });
  request().then(render).catch(error => { notice.textContent = error.message; });
})();

// Off-node copies: per node, on this node's own page. Secrets are write-only.
(() => {
  const toggle = document.getElementById('destination-on');
  const form = document.getElementById('destination-form');
  if (!toggle || !form) return;
  const status = document.getElementById('destination-status');
  const statusText = document.getElementById('destination-status-text');
  const notice = document.getElementById('backup-notice');
  const kind = document.getElementById('destination-type');
  const field = id => document.getElementById(id);
  const STATES = ['off', 'waiting', 'uploaded', 'failed'];
  async function call(body) {
    const response = await fetch('api.php', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'},
      body: JSON.stringify(body)});
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || 'Off-node copy settings are unavailable.');
    return data;
  }
  function showKind() {
    form.querySelectorAll('fieldset[data-kind]').forEach(set => { set.hidden = set.dataset.kind !== kind.value; });
  }
  function render(data) {
    const place = data.destination || {enabled: false};
    const upload = data.uploadStatus || {state: 'off'};
    const state = STATES.includes(upload.state) ? upload.state : 'off';
    status.className = `upload-status is-${state}`;
    const when = upload.lastUploadLocal ? ` Last copy: ${upload.lastUploadLocal}.` : '';
    const checked = upload.checkedLocal ? ` Checked: ${upload.checkedLocal}.` : '';
    statusText.textContent = `${upload.message || 'Off-node copies are off.'}${when}${checked}`;
    toggle.checked = place.enabled === true;
    toggle.disabled = false;
    if (['folder', 'sftp', 's3', 'smb', 'nfs', 'rclone'].includes(place.type)) kind.value = place.type;
    field('d-path').value = place.type === 'folder' ? (place.path || '') : '';
    field('d-removable').checked = place.removable === true;
    field('d-host').value = place.host || '';
    field('d-port').value = String(place.port || 22);
    field('d-user').value = place.user || '';
    field('d-directory').value = place.directory || '';
    field('d-public-key').value = place.publicKey || 'Save to create this node\'s key.';
    field('d-endpoint').value = place.endpoint || '';
    field('d-region').value = place.region || '';
    field('d-bucket').value = place.bucket || '';
    field('d-prefix').value = place.prefix || '';
    field('d-access').value = '';
    field('d-access').placeholder = place.accessKeyHint ? `Saved (${place.accessKeyHint}); leave blank to keep` : '';
    field('d-secret').value = '';
    field('d-secret').placeholder = place.secretSaved ? 'Saved; leave blank to keep' : '';
    field('d-shost').value = place.type === 'smb' ? (place.host || '') : '';
    field('d-sshare').value = place.share || '';
    field('d-spath').value = place.type === 'smb' ? (place.path || '') : '';
    field('d-suser').value = place.type === 'smb' ? (place.user || '') : '';
    field('d-spass').value = '';
    field('d-spass').placeholder = place.passwordSaved ? 'Saved; leave blank to keep' : '';
    field('d-sdomain').value = place.domain || '';
    field('d-sver').value = place.smbVersion || '3.0';
    field('d-nhost').value = place.type === 'nfs' ? (place.host || '') : '';
    field('d-nexport').value = place.export || '';
    field('d-npath').value = place.type === 'nfs' ? (place.path || '') : '';
    field('d-remote').value = place.remote || '';
    field('d-rpath').value = place.type === 'rclone' ? (place.path || '') : '';
    form.hidden = !toggle.checked;
    showKind();
    document.dispatchEvent(new CustomEvent('asrplus-destination', {detail: place.enabled === true}));
  }
  function settings() {
    const value = {enabled: true, type: kind.value};
    if (kind.value === 'folder') Object.assign(value, {path: field('d-path').value.trim(), removable: field('d-removable').checked});
    if (kind.value === 'sftp') Object.assign(value, {host: field('d-host').value.trim(), port: Number(field('d-port').value),
      user: field('d-user').value.trim(), directory: field('d-directory').value.trim()});
    if (kind.value === 's3') Object.assign(value, {endpoint: field('d-endpoint').value.trim(), region: field('d-region').value.trim(),
      bucket: field('d-bucket').value.trim(), prefix: field('d-prefix').value.trim(),
      accessKey: field('d-access').value.trim(), secretKey: field('d-secret').value});
    if (kind.value === 'smb') Object.assign(value, {host: field('d-shost').value.trim(), share: field('d-sshare').value.trim(),
      path: field('d-spath').value.trim(), user: field('d-suser').value.trim(), password: field('d-spass').value,
      domain: field('d-sdomain').value.trim(), smbVersion: field('d-sver').value});
    if (kind.value === 'nfs') Object.assign(value, {host: field('d-nhost').value.trim(), export: field('d-nexport').value.trim(),
      path: field('d-npath').value.trim()});
    if (kind.value === 'rclone') Object.assign(value, {remote: field('d-remote').value.trim(), path: field('d-rpath').value.trim()});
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
  kind.addEventListener('change', showKind);
  toggle.addEventListener('change', () => {
    if (toggle.checked) { form.hidden = false; showKind(); return; }
    form.hidden = true;
    void run({action: 'destinationSave', destination: {enabled: false}});
  });
  form.addEventListener('submit', event => { event.preventDefault(); void run({action: 'destinationSave', destination: settings()}); });
  field('destination-test').addEventListener('click', () => {
    notice.textContent = 'Testing the destination…';
    void run({action: 'destinationTest'});
  });
  call({action: 'destination'}).then(render).catch(error => { statusText.textContent = error.message; });
})();

// Restore from an off-node copy: only offered while off-node copies are on.
(() => {
  const panel = document.getElementById('offnode-restore');
  if (!panel) return;
  const notice = document.getElementById('offnode-notice');
  const row = document.getElementById('offnode-pick-row');
  const pick = document.getElementById('offnode-pick');
  const buttons = ['offnode-list', 'offnode-check', 'offnode-restore-go'].map(id => document.getElementById(id));
  async function call(body) {
    const response = await fetch('api.php', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'}, body: JSON.stringify(body)});
    const data = await response.json();
    if (!data.ok) throw new Error(data.error || 'The off-node copy is unavailable.');
    return data;
  }
  async function run(body, after) {
    buttons.forEach(button => { button.disabled = true; });
    try {
      const data = await call(body);
      notice.textContent = data.message || '';
      if (after) after(data);
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      buttons.forEach(button => { button.disabled = false; });
    }
  }
  document.addEventListener('asrplus-destination', event => { panel.hidden = event.detail !== true; });
  document.getElementById('offnode-list').addEventListener('click', () => {
    notice.textContent = 'Looking at the destination…';
    void run({action: 'offnodeList'}, data => {
      pick.replaceChildren();
      (data.copies || []).forEach(copy => pick.add(new Option(`${copy.label} (${copy.sizeKb} KB)`, copy.id)));
      row.hidden = pick.options.length === 0;
      notice.textContent = pick.options.length ? `Found ${pick.options.length} copies from this node.` : 'No copies from this node were found at the destination.';
    });
  });
  document.getElementById('offnode-check').addEventListener('click', () => {
    if (!pick.value) return;
    notice.textContent = 'Fetching and checking the copy…';
    void run({action: 'offnodeCheck', backup: pick.value});
  });
  document.getElementById('offnode-restore-go').addEventListener('click', () => {
    if (!pick.value) return;
    if (!window.confirm(`Restore this node's settings from the off-node copy of ${pick.selectedOptions[0].text}? Current settings will be replaced. A safety copy is saved first, and everything is put back if the restore fails.`)) return;
    notice.textContent = 'Fetching, checking and restoring…';
    void run({action: 'offnodeRestore', backup: pick.value});
  });
})();
