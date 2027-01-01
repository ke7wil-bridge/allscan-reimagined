'use strict';
// Join page (a node that is not set up yet, or one that wants to leave). Server values are shown with textContent only.
(() => {
  const $ = (id) => document.getElementById(id);
  let limitInstalled = false;
  let busy = false;
  let previewed = '';   // the master fingerprint the administrator is asked to confirm
  const grouped = (fp) => String(fp).replace(/^SHA256:/, '').replace(/(.{4})(?=.)/g, '$1 ').replace(/^/, 'SHA256: ');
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
    const member = data.role === 'member';
    const master = data.role === 'controller';
    $('join-form').hidden = member || master || Boolean(data.joining);
    $('finish-section').hidden = member || master || !data.joining;
    $('leave-section').hidden = !member;
    limitInstalled = member && data.limitInstalled === true;
    $('j-cancel').hidden = !data.joining;
    $('join-intro').textContent = member ? 'This node already belongs to a network.'
      : master ? 'This node runs a network. Use the Nodes page to add nodes.'
        : 'Step 1: tell the master who you are. You get a join code. Give it to the network’s administrator. Step 2: they send back an approval code and you finish here. Nothing changes on this node until step 2.';
  }
  $('j-start').addEventListener('click', () => void act({
    action: 'join-start', node: $('j-node').value.trim(), address: $('j-address').value.trim(),
    label: $('j-label').value.trim(), allowBridgeControl: $('j-bridge').checked,
  }, (data) => {
    $('j-code').value = data.code; $('j-fingerprint').textContent = grouped(data.fingerprint);
    $('j-bridge-note').textContent = data.bridgeControl ? 'Remote bridge control is ON for this node.' : 'Remote bridge control is OFF for this node.';
    $('join-code-box').hidden = false; $('finish-section').hidden = false; $('j-cancel').hidden = false;
  }));
  $('j-check').addEventListener('click', () => void act({ action: 'finish-preview', code: $('j-approval').value.trim() }, (data) => {
    const p = data.preview;
    previewed = p.masterFingerprint;
    $('c-network').textContent = p.network; $('c-master').textContent = `node ${p.masterNode}`; $('c-fp').textContent = grouped(p.masterFingerprint);
    $('j-master-ok').checked = false; $('j-finish').disabled = true; $('j-confirm').hidden = false;
  }));
  $('j-master-ok').addEventListener('change', () => { $('j-finish').disabled = !$('j-master-ok').checked; });
  $('j-approval').addEventListener('input', () => { $('j-confirm').hidden = true; previewed = ''; });
  $('j-finish').addEventListener('click', () => {
    if (!previewed || !$('j-master-ok').checked) return;
    void act({ action: 'finish', code: $('j-approval').value.trim(), masterFingerprint: previewed }, () => {
      $('j-approval').value = ''; $('j-code').value = ''; $('j-confirm').hidden = true; previewed = ''; shown({ role: 'member' });
    });
  });
  $('j-cancel').addEventListener('click', () => {
    if (confirm('Forget this join code and start over? Nothing has changed on this node.')) {
      void act({ action: 'cancel-join' }, () => { $('join-code-box').hidden = true; $('j-confirm').hidden = true; shown({ role: 'none', joining: null }); });
    }
  });
  $('j-leave').addEventListener('click', () => {
    const plain = 'Leave this network? ASRPlus is turned off on this node and its network settings, keys and report history are removed. ASR itself is not touched.';
    const withLimit = 'Leave this network? The station limit is installed on this node, so leaving also turns it off and restarts Asterisk. Any calls on this node drop for about a minute, so this is refused while a station is connected. ASRPlus is then turned off here and its network settings, keys and report history are removed. ASR itself is not touched.';
    if (!confirm(limitInstalled ? withLimit : plain)) return;
    const body = limitInstalled ? { action: 'leave', turnOffLimit: true } : { action: 'leave' };
    void act(body, () => shown({ role: 'none', joining: null }));
  });
  call(null).then(shown).catch((error) => say(error.message, true));
})();
