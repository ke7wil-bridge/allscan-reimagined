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

  function render(data) {
    view = data;
    if (data.recording) renderRecording(data.recording);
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
    if (busy || edited || recEdited) return;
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
