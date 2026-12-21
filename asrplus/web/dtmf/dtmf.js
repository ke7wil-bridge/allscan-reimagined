'use strict';
// DTMF buttons page. Every value from the server is shown with textContent
// or as an input's value.
(() => {
  const $ = (id) => document.getElementById(id);
  let busy = false;
  let edited = false;
  let most = 24;
  let own = [];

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

  function cell(row, text) {
    const td = document.createElement('td');
    td.textContent = text;
    row.append(td);
    return td;
  }

  function nodeState(node) {
    if (node.controller) return 'This node';
    if (!node.online) return 'Not reporting';
    if (node.note) return node.note;
    if (node.settings === 'applied') return 'Showing the shared buttons';
    if (node.settings === 'default') return 'Off';
    return node.settings === 'failed' || node.settings === 'drift' ? 'Settings problem' : 'On the way';
  }

  function rows() {
    return [...$('buttons').querySelectorAll('tbody tr')].map((row) => ({
      label: row.querySelector('[data-field="label"]').value.trim(),
      command: row.querySelector('[data-field="command"]').value.trim(),
    }));
  }

  function control(text, label, onClick) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = text;
    button.setAttribute('aria-label', label);
    button.addEventListener('click', onClick);
    return button;
  }

  function input(field, value, label, size) {
    const box = document.createElement('input');
    box.type = 'text';
    box.dataset.field = field;
    box.value = value;
    box.maxLength = 41;
    box.size = size;
    box.autocomplete = 'off';
    box.setAttribute('aria-label', label);
    return box;
  }

  function drawButtons(list) {
    const body = $('buttons').querySelector('tbody');
    body.replaceChildren();
    list.forEach((item, index) => {
      const row = document.createElement('tr');
      cell(row, '').append(input('label', item.label, `Name of button ${index + 1}`, 12));
      cell(row, '').append(input('command', item.command, `DTMF command of button ${index + 1}`, 9));
      const move = (by) => () => {
        const next = rows();
        const [taken] = next.splice(index, 1);
        next.splice(Math.max(0, Math.min(next.length, index + by)), 0, taken);
        edited = true;
        drawButtons(next);
      };
      cell(row, '').append(
        control('↑', `Move button ${index + 1} up`, move(-1)),
        control('↓', `Move button ${index + 1} down`, move(1)),
        control('Remove', `Remove button ${index + 1}`, () => {
          const next = rows();
          next.splice(index, 1);
          edited = true;
          drawButtons(next);
        }));
      body.append(row);
    });
    $('add').disabled = list.length >= most;
  }

  function render(data) {
    most = data.most;
    own = data.thisNode || [];
    $('most').textContent = String(most);
    if (!edited) {
      $('share-on').checked = data.on;
      drawButtons(data.commands);
    }
    $('copy-own').disabled = !own.length;
    const body = $('nodes').querySelector('tbody');
    body.replaceChildren();
    for (const node of data.nodes) {
      const row = document.createElement('tr');
      cell(row, `${node.label} (${node.node})`);
      cell(row, data.on ? nodeState(node) : 'Off');
      body.append(row);
    }
  }

  $('buttons').addEventListener('input', () => { edited = true; });
  $('share-on').addEventListener('input', () => { edited = true; });
  $('add').addEventListener('click', () => {
    edited = true;
    drawButtons([...rows(), { label: '', command: '*' }]);
    const boxes = $('buttons').querySelectorAll('[data-field="label"]');
    boxes[boxes.length - 1]?.focus();
  });
  $('copy-own').addEventListener('click', () => {
    if (rows().length && !window.confirm('Replace the list below with this node\'s ASR buttons?')) return;
    edited = true;
    drawButtons(own.slice(0, most));
  });
  $('share-save').addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    $('share-save').disabled = true;
    try {
      const data = await call({ action: 'save', on: $('share-on').checked, commands: rows() });
      edited = false;
      render(data);
      notice(data.message || 'Saved.', 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      $('share-save').disabled = false;
    }
  });

  call().then(render).catch((error) => notice(error.message));
})();
