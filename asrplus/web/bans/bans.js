'use strict';
// Bans page. Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  let busy = false;
  let shareEdited = false;

  function notice(text, kind = 'error') {
    const box = $('notice');
    box.className = kind;
    box.textContent = text || '';
  }

  async function call(body) {
    const options = { credentials: 'same-origin', cache: 'no-store' };
    if (body) {
      options.method = 'POST';
      options.headers = { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' };
      options.body = JSON.stringify(body);
    }
    const response = await fetch('api.php', options);
    let data;
    try { data = await response.json(); } catch { data = { ok: false, error: 'The server gave no answer.' }; }
    if (!data.ok) throw new Error(data.error || 'Request failed.');
    return data;
  }

  async function act(body, buttons) {
    if (busy) return false;
    busy = true;
    buttons.forEach((button) => { button.disabled = true; });
    try {
      const data = await call(body);
      render(data);
      notice(data.message || 'Done.', 'info');
      return true;
    } catch (error) {
      notice(error.message);
      return false;
    } finally {
      busy = false;
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  function cell(row, text) {
    const td = document.createElement('td');
    td.textContent = text;
    row.append(td);
    return td;
  }

  function nodeState(node) {
    if (node.controller) return 'This node (ASR keeps the lists here)';
    if (!node.allowed) return 'Does not accept network bans';
    if (!node.online) return 'Not reporting';
    if (node.settings === 'applied') return 'Ready';
    if (node.settings === 'default') return 'Off';
    return node.settings === 'failed' || node.settings === 'drift' ? 'Settings problem' : 'Settings on the way';
  }

  function endText(epoch) {
    return epoch ? new Date(epoch * 1000).toLocaleString() : 'Permanent';
  }

  function render(data) {
    if (!shareEdited) $('share-on').checked = data.on;
    const body = $('nodes').querySelector('tbody');
    body.replaceChildren();
    for (const node of data.nodes) {
      const row = document.createElement('tr');
      cell(row, `${node.label} (${node.node})`);
      cell(row, data.on ? nodeState(node) : 'Off');
      body.append(row);
    }
    $('ban-panel').hidden = !data.on;
    $('list-panel').hidden = !data.on;
    const select = $('ban-duration');
    if (!select.options.length) {
      for (const [value, label] of Object.entries(data.durations)) select.add(new Option(label, value));
      select.value = '1w';
    }
    $('list-problem').textContent = data.problem || (data.bans.length ? '' : 'No bans.');
    const list = $('bans').querySelector('tbody');
    list.replaceChildren();
    for (const ban of data.bans) {
      const row = document.createElement('tr');
      cell(row, ban.value);
      cell(row, ban.kind === 'node' ? 'Node' : 'Callsign');
      cell(row, endText(ban.expiresAt));
      cell(row, ban.reason);
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Remove';
      button.addEventListener('click', () => {
        if (window.confirm(`Remove the ban on ${ban.value} from every node?`)) {
          void act({ action: 'unban', kind: ban.kind, value: ban.value }, [button]);
        }
      });
      cell(row, '').append(button);
      list.append(row);
    }
  }

  $('share-on').addEventListener('input', () => { shareEdited = true; });
  $('share-save').addEventListener('click', async () => {
    if (await act({ action: 'save', on: $('share-on').checked }, [$('share-save')])) shareEdited = false;
  });
  $('ban-go').addEventListener('click', async () => {
    const value = $('ban-value').value.trim().toUpperCase();
    if (!value) { notice('Enter a callsign or node number.'); return; }
    const kind = $('ban-kind').value;
    if (!window.confirm(`Ban ${value} on every node?`)) return;
    if (await act({ action: 'ban', kind, value, duration: $('ban-duration').value, reason: $('ban-reason').value.trim() }, [$('ban-go')])) {
      $('ban-value').value = '';
      $('ban-reason').value = '';
    }
  });

  call().then(render).catch((error) => notice(error.message));
})();
