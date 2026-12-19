'use strict';
// Capacity limit page. Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  let view = null;
  let included = new Set();
  let edited = false;
  let busy = false;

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

  async function act(body) {
    if (busy) return;
    busy = true;
    $('save').disabled = true;
    try {
      const data = await call(body);
      edited = false;
      render(data);
      notice(data.message || 'Saved.', 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      $('save').disabled = false;
    }
  }

  function cell(row, text, className) {
    const td = document.createElement('td');
    td.textContent = text;
    if (className) td.className = className;
    row.append(td);
    return td;
  }

  function nodeState(node) {
    const status = node.node_status;
    if (!node.online) return ['Not reporting', 'state-warn'];
    if (node.included && node.settings !== 'applied' && !node.controller) return ['Settings on the way', 'state-warn'];
    if (!status) return [node.included ? 'Waiting for the node' : 'Off', node.included ? 'state-warn' : ''];
    if (status.message) return [status.message, 'state-error'];
    if (status.restartNeeded) return ['Restart needed', 'state-warn'];
    if (status.phase === 'installed') {
      if (status.live && !status.live.available) return ['Not answering', 'state-error'];
      return [status.live && status.live.enforce ? 'Refusing when full' : 'Counting only', 'state-ok'];
    }
    if (status.phase === 'removing') return ['Being removed', 'state-warn'];
    return [node.included ? 'Installing' : 'Off', node.included ? 'state-warn' : ''];
  }

  function renderNodes() {
    const body = $('nodes').tBodies[0];
    body.replaceChildren();
    view.nodes.forEach((node) => {
      const row = document.createElement('tr');
      const td = document.createElement('td');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = included.has(node.id);
      box.setAttribute('aria-label', `Capacity limit on ${node.label}`);
      box.addEventListener('change', () => {
        if (box.checked) included.add(node.id); else included.delete(node.id);
        edited = true;
      });
      td.append(box);
      row.append(td);
      cell(row, `${node.label} (${node.node})${node.controller ? ', master' : ''}`);
      const live = node.node_status && node.node_status.live;
      cell(row, live && live.connected !== null ? `${live.connected} of ${live.limit}` : '–', 'num');
      cell(row, live && live.refused24h !== null ? String(live.refused24h) : '–', 'num');
      const [text, className] = nodeState(node);
      cell(row, text, className);
      const action = document.createElement('td');
      if (node.node_status && node.node_status.restartNeeded && node.online) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'Restart Asterisk';
        button.addEventListener('click', () => {
          if (window.confirm(`Restart Asterisk on ${node.label}? Every station on it is disconnected for a few seconds.`)) {
            act({ action: 'restart', node: node.id }).catch(ignore);
          }
        });
        action.append(button);
      }
      row.append(action);
      body.append(row);
    });
  }

  function render(data) {
    view = data;
    if (!edited) {
      included = new Set(data.nodes.filter((node) => node.included).map((node) => node.id));
      $('limit').value = String(data.limit);
      $('enforce').checked = Boolean(data.enforce);
    }
    $('limit').min = String(data.limitRange[0]);
    $('limit').max = String(data.limitRange[1]);
    renderNodes();
    $('save').disabled = busy;
  }

  const ignore = () => {}; // act() and refresh() already show their own errors on the page

  async function refresh() {
    if (busy || edited) return;
    try {
      render(await call());
    } catch (error) {
      notice(error.message);
    }
  }

  ['limit', 'enforce'].forEach((id) => $(id).addEventListener('input', () => { edited = true; }));
  $('save').addEventListener('click', () => {
    const limit = Number($('limit').value);
    if (!Number.isInteger(limit) || limit < view.limitRange[0] || limit > view.limitRange[1]) {
      notice(`The limit must be a whole number from ${view.limitRange[0]} to ${view.limitRange[1]}.`);
      return;
    }
    act({ action: 'save', limit, enforce: $('enforce').checked, nodes: [...included] }).catch(ignore);
  });
  refresh().catch(ignore);
  setInterval(() => refresh().catch(ignore), 10000);
})();
