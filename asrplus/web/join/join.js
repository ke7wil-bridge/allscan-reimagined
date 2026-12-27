'use strict';
// Join page (a node that is not set up yet). Server values are shown with textContent only.
(() => {
  const $ = (id) => document.getElementById(id);
  let busy = false;
  async function call(body) {
    const options = { credentials: 'same-origin', cache: 'no-store' };
    if (body) {
      options.method = 'POST';
      options.headers = { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' };
      options.body = JSON.stringify(body);
    }
    const response = await fetch('../nodes/api.php', options);
    let data;
    try { data = await response.json(); } catch { data = { ok: false, error: 'The server gave no answer.' }; }
    if (!data.ok) throw new Error(data.error || 'Request failed.');
    return data;
  }
  function say(text, bad = false) { const box = $('notice'); box.textContent = text; box.className = bad ? '' : 'info'; }
  async function act(body, after) {
    if (busy) return;
    busy = true;
    try { const data = await call(body); say(data.message || ''); after(data); } catch (error) { say(error.message, true); } finally { busy = false; }
  }
  function shown(data) {
    if (data.role === 'controller' || data.role === 'member') {
      $('join-form').hidden = true; $('finish-section').hidden = true;
      $('join-intro').textContent = data.role === 'member' ? 'This node already belongs to a network.' : 'This node runs a network. Use the Nodes page to add nodes.';
    } else if (data.joining) { $('finish-section').hidden = false; }
  }
  $('j-start').addEventListener('click', () => act({
    action: 'join-start', node: $('j-node').value.trim(), address: $('j-address').value.trim(),
    label: $('j-label').value.trim(), allowBridgeControl: $('j-bridge').checked,
  }, (data) => {
    $('j-code').value = data.code; $('j-fingerprint').textContent = data.fingerprint;
    $('j-bridge-note').textContent = data.bridgeControl ? 'Remote bridge control is ON for this node.' : 'Remote bridge control is OFF for this node.';
    $('join-code-box').hidden = false; $('finish-section').hidden = false;
  }));
  $('j-finish').addEventListener('click', () => act({ action: 'finish', code: $('j-approval').value.trim() }, (data) => {
    $('j-approval').value = ''; $('j-code').value = ''; shown({ role: 'member' });
  }));
  call(null).then(shown).catch((error) => say(error.message, true));
})();
