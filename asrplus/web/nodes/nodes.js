'use strict';
// Nodes page (master). Every value from the server is shown with textContent, never as HTML.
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

  function say(text, bad = false) {
    const box = $('notice');
    box.textContent = text;
    box.className = bad ? '' : 'info';
    box.tabIndex = -1;
  }

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function row(title, detail, buttons) {
    const item = el('div', undefined, 'nodes-row');
    const body = el('div', undefined, 'nodes-row-body');
    body.append(el('strong', title), el('span', detail, 'muted'));
    item.append(body);
    if (buttons.length) { const actions = el('div', undefined, 'nodes-row-actions'); actions.append(...buttons); item.append(actions); }
    return item;
  }

  function button(label, handler) {
    const b = el('button', label);
    b.type = 'button';
    b.addEventListener('click', handler);
    return b;
  }

  function ask({ title, text, yes, field }) {
    const dialog = $('nodes-dialog');
    $('nodes-dialog-title').textContent = title;
    $('nodes-dialog-text').textContent = text;
    const input = $('nodes-dialog-field');
    const label = $('nodes-dialog-field-label');
    input.hidden = label.hidden = !field;
    input.value = '';
    if (field) label.textContent = field;
    $('nodes-dialog-yes').textContent = yes;
    return new Promise((resolve) => {
      const done = (value) => { dialog.close(); $('nodes-dialog-yes').onclick = $('nodes-dialog-no').onclick = null; resolve(value); };
      $('nodes-dialog-yes').onclick = () => done(field ? input.value.trim() : true);
      $('nodes-dialog-no').onclick = () => done(null);
      dialog.addEventListener('cancel', () => done(null), { once: true });
      dialog.showModal();
    });
  }

  function render(data) {
    const members = $('members'); members.replaceChildren();
    const bridges = $('bridge-list'); bridges.replaceChildren();
    for (const m of data.members) {
      const buttons = m.controller ? [] : [button('Remove', () => removeNode(m))];
      members.append(row(`${m.label} (node ${m.node})`, m.controller ? 'This master' : (m.address || ''), buttons));
      bridges.append(row(`${m.label} (node ${m.node})`, m.bridgeControl ? 'The master can control this node’s bridges' : 'Bridge control is off', []));
    }
    const pending = $('pending'); pending.replaceChildren();
    if (!data.pending.length) pending.append(el('p', 'Nothing is waiting.', 'muted'));
    for (const p of data.pending) {
      const item = row(`${p.label} (node ${p.node})`, `${p.address} · bridge control ${p.bridgeControl ? 'ON' : 'off'} · about ${p.minutesLeft} min left`, []);
      const fp = el('p'); fp.append('Fingerprint: ', el('code', p.fingerprint));
      item.querySelector('.nodes-row-body').append(fp);
      const actions = el('div', undefined, 'nodes-row-actions');
      actions.append(button('Approve', () => approve(p)), button('Dismiss', () => dismiss(p)));
      item.append(actions);
      pending.append(item);
    }
  }

  async function run(body, ok) {
    if (busy) return null;
    busy = true;
    try { const data = await call(body); render(data); say(data.message || ok || ''); return data; }
    catch (error) { say(error.message, true); return null; }
    finally { busy = false; }
  }

  async function approve(p) {
    const typed = await ask({ title: `Approve node ${p.node}?`, yes: 'Approve',
      text: `${p.label} will be able to receive this network's commands. Type the fingerprint exactly as it appears on that node's own join page, to prove you are approving the right one. Bridge control will be ${p.bridgeControl ? 'ON' : 'off'}.`,
      field: 'Fingerprint shown on the node' });
    if (typed === null) return;
    const data = await run({ action: 'approve', id: p.id, fingerprint: typed });
    if (data && data.approval) { $('approval-code').value = data.approval; $('approval-box').hidden = false; $('approval-code').focus(); }
    if (data && data.note) say(`${data.message} ${data.note}`);
  }
  async function dismiss(p) { await run({ action: 'dismiss', id: p.id }); }
  async function removeNode(m) {
    const typed = await ask({ title: `Remove ${m.label}?`, yes: 'Remove',
      text: `The master stops talking to node ${m.node} straight away and forgets its keys. Type the node number to confirm.`, field: 'Node number' });
    if (typed === null) return;
    await run({ action: 'remove', node: m.node, confirm: typed });
  }

  $('join-submit').addEventListener('click', async () => {
    const data = await run({ action: 'submit', code: $('join-code').value.trim() });
    if (data) $('join-code').value = '';
  });
  $('approval-copy').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText($('approval-code').value); say('Copied.'); } catch { $('approval-code').select(); say('Select the code and copy it.'); }
  });
  $('approval-hide').addEventListener('click', () => { $('approval-code').value = ''; $('approval-box').hidden = true; });

  call(null).then((data) => render(data)).catch((error) => say(error.message, true));
  setInterval(() => { if (!busy && !document.hidden) call(null).then(render).catch(() => {}); }, 15000);
})();
