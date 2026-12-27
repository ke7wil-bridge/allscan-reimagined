'use strict';
// Capacity limit page. Every value from the server is shown with textContent.
(() => {
  // This script serves the Station limit, Idle disconnect and Always allowed pages; a page
  // holds only its own sections, so an element that is not on this page is a detached stand-in
  // and the code for the other sections simply has nothing to show or send.
  const ghosts = {};
  const has = (id) => document.getElementById(id) !== null;
  const $ = (id) => document.getElementById(id) || (ghosts[id] ||= (() => {
    const table = document.createElement('table');
    table.append(document.createElement('tbody'));
    return table;
  })());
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
    const response = await fetch('../capacity/api.php', options);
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
    if (status.restartNeeded) return [status.docker ? 'Press Restart now to start the limit' : 'Restart needed', 'state-warn'];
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
        const docker = node.node_status.docker === true;
        button.textContent = docker ? 'Restart now' : 'Restart Asterisk';
        button.addEventListener('click', () => {
          const warning = docker
            ? `Restart ${node.label} now? Calls on this node drop for about 1 minute. The capacity limit starts as soon as the node is back.`
            : `Restart Asterisk on ${node.label}? Every station on it is disconnected for a few seconds.`;
          if (window.confirm(warning)) {
            act({ action: 'restart', node: node.id }).catch(ignore);
          }
        });
        action.append(button);
      }
      row.append(action);
      body.append(row);
    });
  }

  // ---- refusal recording
  let recEdited = false;
  let recAudio = null;
  const recKind = () => document.querySelector('input[name="rec-kind"]:checked').value;

  function recLayout() {
    const on = $('rec-on').checked;
    $('rec-body').hidden = !on;
    const upload = recKind() === 'upload';
    $('rec-text-box').hidden = upload;
    $('rec-upload-box').hidden = !upload;
  }

  function renderRecording(info) {
    $('rec-max').textContent = String(info.maxSeconds);
    $('rec-text').maxLength = info.maxText;
    if (!recEdited) {
      $('rec-on').checked = info.mode !== 'off';
      const voices = $('rec-voice');
      voices.replaceChildren();
      info.voices.forEach((voice) => {
        const option = document.createElement('option');
        option.value = voice.id;
        option.textContent = voice.label;
        voices.append(option);
      });
      if (info.voice) voices.value = info.voice;
      if (info.mode === 'text') $('rec-text').value = info.text;
      document.querySelector(`input[name="rec-kind"][value="${info.mode === 'upload' ? 'upload' : 'text'}"]`).checked = true;
    }
    $('rec-play').disabled = !info.hasAudio;
    $('rec-status').textContent = info.hasAudio
      ? (info.mode === 'off' ? 'A recording is saved but turned off.' : `Playing a ${info.seconds} second recording${info.name ? ` (${info.name})` : ''}.`)
      : (info.voices.length || info.mode === 'upload' ? 'No recording yet.' : 'No voices are installed here; upload a recording instead.');
    recLayout();
  }

  async function recAct(body, okText) {
    if (busy) return;
    busy = true;
    $('rec-save').disabled = true;
    try {
      const data = await call(body);
      recEdited = false;
      render(data);
      notice(okText, 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      $('rec-save').disabled = false;
    }
  }

  function readFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
      reader.onerror = () => reject(new Error('That file could not be read.'));
      reader.readAsDataURL(file);
    });
  }

  $('rec-on').addEventListener('change', async () => {
    recEdited = true;
    recLayout();
    if (!$('rec-on').checked) {
      recEdited = false;
      await recAct({ action: 'recording-off' }, 'The message is turned off. Refused stations are disconnected silently.');
    } else if (view && view.recording.hasAudio) {
      recEdited = false;
      await recAct({ action: 'recording-on' }, 'The message is turned on.');
    }
  });
  document.querySelectorAll('input[name="rec-kind"]').forEach((box) => box.addEventListener('change', () => { recEdited = true; recLayout(); }));
  ['rec-text', 'rec-voice'].forEach((id) => $(id).addEventListener('input', () => { recEdited = true; }));
  $('rec-save').addEventListener('click', async () => {
    try {
      if (recKind() === 'text') {
        await recAct({ action: 'recording-text', text: $('rec-text').value, voice: $('rec-voice').value }, 'Recording made. Nodes get it shortly.');
      } else {
        const file = $('rec-file').files[0];
        if (!file) { notice('Choose an audio file first.'); return; }
        if (file.size > 3000000) { notice('That file is too large (3 MB at most).'); return; }
        await recAct({ action: 'recording-upload', name: file.name, data: await readFile(file) }, 'Recording made. Nodes get it shortly.');
      }
    } catch (error) {
      notice(error.message);
    }
  });
  $('rec-play').addEventListener('click', async () => {
    try {
      const data = await call({ action: 'recording-preview' });
      if (recAudio) recAudio.pause();
      recAudio = new Audio(`data:audio/wav;base64,${data.wav}`);
      await recAudio.play();
    } catch (error) {
      notice(error.message);
    }
  });

  // ---- idle disconnect
  let idleEdited = false;
  const idleFields = ['idle-mode', 'idle-t1-on', 'idle-t1-percent', 'idle-t1-minutes', 'idle-t2-on',
    'idle-t2-percent', 'idle-t2-minutes', 'idle-interval', 'idle-hourly', 'idle-protected'];
  const BLOCKERS = {
    monitor_mode: 'watch only', below_tier: 'not full enough', no_eligible_station: 'nobody idle long enough',
    paused: 'paused on the node', clock_not_synchronized: 'clock not synchronized',
    asr_update_running: 'ASR update running', ledger_and_service_differ: 'counts still settling',
    rate_minimum_interval: 'waiting between disconnects', rate_hourly_limit: 'hourly limit reached',
    evidence_unavailable: 'activity log not readable yet', settings_problem: 'settings problem',
  };

  function setRange(id, range) {
    $(id).min = String(range[0]);
    $(id).max = String(range[1]);
  }

  function renderIdle(info) {
    setRange('idle-t1-percent', info.ranges.idleTier1Percent);
    setRange('idle-t1-minutes', info.ranges.idleTier1Minutes);
    setRange('idle-t2-percent', info.ranges.idleTier2Percent);
    setRange('idle-t2-minutes', info.ranges.idleTier2Minutes);
    setRange('idle-interval', info.ranges.idleMinInterval);
    setRange('idle-hourly', info.ranges.idleMaxPerHour);
    if (idleEdited) return;
    $('idle-mode').value = info.mode;
    $('idle-t1-on').checked = info.tier1.on;
    $('idle-t1-percent').value = String(info.tier1.percent);
    $('idle-t1-minutes').value = String(info.tier1.minutes);
    $('idle-t2-on').checked = info.tier2.on;
    $('idle-t2-percent').value = String(info.tier2.percent);
    $('idle-t2-minutes').value = String(info.tier2.minutes);
    $('idle-interval').value = String(info.minInterval);
    $('idle-hourly').value = String(info.maxPerHour);
    $('idle-protected').value = info.protected.join(' ');
  }

  function idleText(node) {
    const status = node.node_status;
    const idle = status && status.idle;
    if (!node.included) return ['Off (no capacity limit)', ''];
    if (!node.online) return ['Not reporting', 'state-warn'];
    if (!idle || idle.mode === 'off') return ['Off', ''];
    if (idle.problem) return [idle.problem, 'state-error'];
    const mode = idle.mode === 'enforce' ? 'On' : 'Watch only';
    if (idle.paused) return [`${mode}, paused on the node`, 'state-warn'];
    const live = idle.live;
    if (!live) return [`${mode}, waiting for the first check`, 'state-warn'];
    if (live.error) return [`${mode}: activity log not readable yet (needs an Asterisk restart?)`, 'state-warn'];
    const parts = [`${mode}: ${live.count} of ${live.limit}`];
    if (live.thresholdMinutes !== null) parts.push(`idle ${live.thresholdMinutes} min or more may go`);
    else parts.push('not full enough');
    const next = live.wouldDisconnect && live.wouldDisconnect[0];
    if (next) {
      parts.push(`${idle.mode === 'enforce' ? 'next' : 'would disconnect'} ${next.node} (idle ${next.idleMinutes} min${next.neverTransmitted ? ', never transmitted' : ''})`);
    }
    const why = (live.blockers || []).filter((item) => item !== 'below_tier' && !(idle.mode !== 'enforce' && item === 'monitor_mode'));
    if (idle.mode === 'enforce' && why.length) parts.push(`not acting: ${why.map((item) => BLOCKERS[item] || item).join(', ')}`);
    if (live.lastDisconnected && live.lastDisconnected.at) {
      parts.push(`last disconnected ${live.lastDisconnected.node} at ${new Date(live.lastDisconnected.at * 1000).toLocaleTimeString()}`);
    }
    return [parts.join('; '), 'state-ok'];
  }

  function renderIdleNodes() {
    const body = $('idle-nodes').tBodies[0];
    body.replaceChildren();
    view.nodes.forEach((node) => {
      const row = document.createElement('tr');
      cell(row, `${node.label} (${node.node})`);
      const [text, className] = idleText(node);
      cell(row, text, className);
      const idle = node.node_status && node.node_status.idle;
      cell(row, idle && idle.live && idle.live.disconnected24h !== null ? String(idle.live.disconnected24h) : '–', 'num');
      body.append(row);
    });
  }

  function whole(id) {
    const value = Number($(id).value);
    return Number.isInteger(value) ? value : Number.NaN;
  }

  idleFields.forEach((id) => $(id).addEventListener('input', () => { idleEdited = true; }));
  $('idle-mode').addEventListener('change', () => { idleEdited = true; });
  $('idle-save').addEventListener('click', async () => {
    if (busy) return;
    const protectedNodes = $('idle-protected').value.split(/[\s,]+/).filter(Boolean);
    if (protectedNodes.some((item) => !/^[0-9]{3,10}$/.test(item))) {
      notice('Protected stations must be node numbers.');
      return;
    }
    const idle = {
      mode: $('idle-mode').value,
      tier1: { on: $('idle-t1-on').checked, percent: whole('idle-t1-percent'), minutes: whole('idle-t1-minutes') },
      tier2: { on: $('idle-t2-on').checked, percent: whole('idle-t2-percent'), minutes: whole('idle-t2-minutes') },
      minInterval: whole('idle-interval'), maxPerHour: whole('idle-hourly'), protected: [...new Set(protectedNodes)],
    };
    if ([idle.tier1.percent, idle.tier1.minutes, idle.tier2.percent, idle.tier2.minutes, idle.minInterval, idle.maxPerHour].some(Number.isNaN)) {
      notice('Use whole numbers.');
      return;
    }
    if (idle.mode === 'enforce' && !window.confirm('Turn idle disconnect on? Idle stations on nearly full nodes will be disconnected.')) return;
    busy = true;
    $('idle-save').disabled = true;
    try {
      const data = await call({ action: 'idle-save', idle });
      idleEdited = false;
      render(data);
      notice(data.message || 'Saved.', 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      $('idle-save').disabled = false;
    }
  });

  // ---- exemptions
  let exemptEdited = false;
  ['exempt-bridges', 'exempt-on', 'exempt-list', 'exempt-echolink', 'exempt-iax'].forEach((id) => $(id).addEventListener('input', () => { exemptEdited = true; }));

  function renderExempt(info) {
    $('exempt-network').textContent = info.network.length ? `Always exempt: this network's nodes (${info.network.join(' ')}).` : '';
    if (exemptEdited) return;
    $('exempt-bridges').value = info.bridges.join(' ');
    $('exempt-on').checked = info.whitelist.on;
    $('exempt-list').value = info.whitelist.nodes.join(' ');
    $('exempt-echolink').value = (info.whitelist.echolink || []).join(' ');
    $('exempt-iax').value = (info.whitelist.iax || []).join(' ');
  }

  const LIST_STATES = {
    'last-good': 'kept its last verified list',
    refused: 'could not verify the list and uses no extra exemptions',
    legacy: 'is using the older settings check; join it again to use the signed exemption list',
  };

  function renderExemptNodes(nodes) {
    const notes = nodes.filter((node) => node.node_status && node.node_status.exemptList && LIST_STATES[node.node_status.exemptList.state])
      .map((node) => `${node.label} ${LIST_STATES[node.node_status.exemptList.state]}.`);
    $('exempt-nodes').textContent = notes.join(' ');
  }

  function nodeList(id) {
    return [...new Set($(id).value.split(/[\s,]+/).filter(Boolean))];
  }

  $('exempt-save').addEventListener('click', async () => {
    if (busy) return;
    const bridges = nodeList('exempt-bridges');
    const nodes = nodeList('exempt-list');
    const echolink = nodeList('exempt-echolink').map((item) => item.toUpperCase());
    const iax = nodeList('exempt-iax').map((item) => item.toUpperCase());
    if ([...bridges, ...nodes].some((item) => !/^[0-9]{3,10}$/.test(item))) {
      notice('Bridges and whitelisted AllStar nodes must be node numbers.');
      return;
    }
    if ([...echolink, ...iax].some((item) => !/^[A-Z0-9][A-Z0-9/_.@:-]{0,39}$/.test(item))) {
      notice('EchoLink and app stations must be callsigns or account names (letters, digits, - / _ . @ :).');
      return;
    }
    busy = true;
    $('exempt-save').disabled = true;
    try {
      const data = await call({ action: 'exempt-save', exempt: { bridges, whitelist: { on: $('exempt-on').checked, nodes, echolink, iax } } });
      exemptEdited = false;
      render(data);
      notice(data.message || 'Saved.', 'info');
    } catch (error) {
      notice(error.message);
    } finally {
      busy = false;
      $('exempt-save').disabled = false;
    }
  });

  function render(data) {
    view = data;
    // Only the sections that are on this page.
    if (data.recording && has('rec-on')) renderRecording(data.recording);
    if (data.idle && has('idle-mode')) renderIdle(data.idle);
    if (data.exempt && has('exempt-on')) renderExempt(data.exempt);
    if (data.nodes && has('exempt-nodes')) renderExemptNodes(data.nodes);
    if (!edited) {
      included = new Set(data.nodes.filter((node) => node.included).map((node) => node.id));
      $('limit').value = String(data.limit);
      $('enforce').checked = Boolean(data.enforce);
    }
    $('limit').min = String(data.limitRange[0]);
    $('limit').max = String(data.limitRange[1]);
    renderNodes();
    renderIdleNodes();
    $('save').disabled = busy;
  }

  const ignore = () => {}; // act() and refresh() already show their own errors on the page

  async function refresh() {
    if (busy || edited || recEdited) return;
    if (idleEdited) {
      try { const data = await call(); view = data; renderIdleNodes(); } catch (error) { notice(error.message); }
      return;
    }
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
