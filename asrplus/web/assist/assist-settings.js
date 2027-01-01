'use strict';
// ASR Assist page. Every value from the server is shown with textContent or
// as an input's value.
(() => {
  const $ = (id) => document.getElementById(id);
  const PROVIDERS = { quick: 'Quick answers', local: 'your computer\'s model', cloud: 'a cloud model' };
  let busy = false;
  let edited = false;
  let panelEdited = false;
  let own = null;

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

  function tick(name, value, checked, text) {
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.dataset[name] = value;
    box.checked = checked;
    label.append(box, ` ${text}`);
    return label;
  }

  function nowText(node) {
    const now = node.assist;
    if (!now) return node.online ? 'Needs a newer ASRPlus' : 'Not known';
    if (now.asr === false) return 'Needs a newer ASR';
    if (!now.on) return 'Off';
    return `On, ${PROVIDERS[now.provider]}${now.provider === 'cloud' && !now.key ? ' (its API key is missing)' : ''}`;
  }

  function sentText(node, on) {
    if (!node.online) return 'Not reporting';
    if (node.settings === 'failed' || node.settings === 'drift') return node.note || 'Settings problem';
    const wanted = on && node.chosen;
    if (node.sent !== wanted) return wanted ? 'Not sent yet. Press Save and send.' : 'Its own';
    if (!node.assist) return 'Its own';
    if (node.assist.network !== wanted || node.settings === 'pending') return 'On the way';
    return wanted ? 'Set from here' : 'Its own';
  }

  function fill(settings) {
    $('s-enabled').checked = settings.enabled;
    $('s-provider').value = settings.provider;
    for (const name of ['localUrl', 'cloudUrl', 'model']) $(`s-${name}`).value = settings[name];
    for (const box of $('share').querySelectorAll('[data-share]')) box.checked = settings.share.includes(box.dataset.share);
    showModel();
  }

  function showModel() {
    const provider = $('s-provider').value;
    $('model').hidden = provider === 'quick';
    for (const part of $('model').querySelectorAll('[data-for]')) part.hidden = part.dataset.for !== provider;
  }

  function drawShare(items) {
    const root = $('share');
    root.replaceChildren();
    const groups = new Map();
    for (const item of items) {
      if (!groups.has(item.group)) {
        const set = document.createElement('fieldset');
        const legend = document.createElement('legend');
        legend.textContent = item.group;
        set.append(legend);
        groups.set(item.group, set);
        root.append(set);
      }
      groups.get(item.group).append(tick('share', item.key, false, item.label));
    }
  }

  function render(data) {
    own = data.thisNode;
    if (!panelEdited) for (const box of document.querySelectorAll('[data-panel]')) box.checked = data.panel[box.dataset.panel] === true;
    const chosen = edited ? new Set(chosenNodes()) : null;
    const body = $('nodes').querySelector('tbody');
    body.replaceChildren();
    for (const node of data.nodes) {
      const row = document.createElement('tr');
      cell(row, '').append(tick('node', node.id, chosen ? chosen.has(node.id) : node.chosen, `${node.label} (${node.node})${node.controller ? ', this node' : ''}`));
      cell(row, nowText(node));
      cell(row, sentText(node, data.nodesOn));
      body.append(row);
    }
    if (!edited) {
      $('nodes-on').checked = data.nodesOn;
      drawShare(data.items);
      fill(data.settings);
    }
  }

  function chosenNodes() {
    return [...$('nodes').querySelectorAll('[data-node]')].filter((box) => box.checked).map((box) => box.dataset.node);
  }

  async function save(button, body, done) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    try {
      const data = await call(body());
      if (done) done();
      render(data);
      notice(data.message || 'Saved.', 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      button.disabled = false;
    }
  }

  const nodesPanel = $('nodes').closest('section');
  nodesPanel.addEventListener('input', () => { edited = true; });
  for (const box of document.querySelectorAll('[data-panel]')) box.addEventListener('input', () => { panelEdited = true; });
  $('s-provider').addEventListener('change', showModel);
  $('copy-own').addEventListener('click', () => {
    if (!own) return;
    edited = true;
    fill(own);
    notice('These are this node\'s own settings. Press Save and send to use them.', 'info');
  });
  $('panel-save').addEventListener('click', () => save($('panel-save'), () => ({
    action: 'save-panel',
    panel: Object.fromEntries([...document.querySelectorAll('[data-panel]')].map((box) => [box.dataset.panel, box.checked])),
  }), () => { panelEdited = false; }));
  $('nodes-save').addEventListener('click', () => save($('nodes-save'), () => ({
    action: 'save-nodes',
    on: $('nodes-on').checked,
    chosen: chosenNodes(),
    settings: {
      enabled: $('s-enabled').checked,
      provider: $('s-provider').value,
      localUrl: $('s-localUrl').value.trim(),
      cloudUrl: $('s-cloudUrl').value.trim(),
      model: $('s-model').value.trim(),
      share: [...$('share').querySelectorAll('[data-share]')].filter((box) => box.checked).map((box) => box.dataset.share),
    },
  }), () => { edited = false; }));

  // Follow the nodes as they take the settings; a half-made edit is never overwritten.
  const load = () => call().then(render);
  load().catch((error) => notice(error.message));
  window.setInterval(() => { if (!busy && !document.hidden) load().catch(() => {}); }, 10000);
})();
