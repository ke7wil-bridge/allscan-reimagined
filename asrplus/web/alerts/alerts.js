'use strict';
// Alerts page. Every value from the server is shown with textContent.
// Secrets are never sent back by the server; a blank secret field keeps the saved one.
(() => {
  const $ = (id) => document.getElementById(id);
  const THRESHOLDS = ['downMinutes', 'staleMinutes', 'capacityPercent', 'reminderHours'];
  let busy = false;
  let data = null;
  let editing = null; // channel id being edited, '' for a new one
  let edited = false; // the settings form has unsaved changes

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
    let answer;
    try { answer = await response.json(); } catch { answer = { ok: false, error: 'The server gave no answer.' }; }
    if (!answer.ok) throw new Error(answer.error || 'Request failed.');
    return answer;
  }

  // Which part of the page a save changed: only that part is redrawn from the server's answer,
  // so a value typed in another part and not saved yet is left alone.
  function savedPart(body) {
    if (body.action !== 'save') return '';
    if (body.settings && body.settings.reports) return 'reports';
    if (body.settings && body.settings.drift) return 'drift';
    return 'settings';
  }

  async function act(body, buttons) {
    if (busy) { notice('Wait a moment: another change is still being saved. Then press the button again.'); return false; }
    busy = true;
    buttons.forEach((button) => { button.disabled = true; });
    try {
      const answer = await call(body);
      render(answer, savedPart(body));
      const failed = answer.testOk === false || answer.problem;
      notice(answer.problem || answer.message || 'Done.', failed ? 'error' : 'info');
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

  function button(text, handler) {
    const item = document.createElement('button');
    item.type = 'button';
    item.textContent = text;
    item.addEventListener('click', () => handler(item));
    return item;
  }

  const when = (epoch) => (epoch ? new Date(epoch * 1000).toLocaleString() : '');

  // What the server needs to keep a saved channel as it is (no secrets: it keeps them).
  function keep(channel) {
    const out = { id: channel.id, type: channel.type, name: channel.name, on: channel.on };
    for (const key of ['from', 'host', 'port', 'security', 'user', 'server', 'topic', 'chat']) {
      if (key in channel) out[key] = channel[key];
    }
    if (Array.isArray(channel.to)) out.to = channel.to.join(', ');
    return out;
  }

  function renderSettings() {
    $('alerts-on').checked = data.on;
    const events = $('events');
    events.replaceChildren();
    for (const [name, label] of Object.entries(data.eventNames)) {
      const wrap = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.dataset.event = name;
      box.checked = Boolean(data.events[name]);
      wrap.append(box, ` ${label}`);
      events.append(wrap);
    }
    for (const name of THRESHOLDS) {
      const input = $(name);
      [input.min, input.max] = data.thresholdRange[name];
      input.value = data.thresholds[name];
    }
    $('quiet-on').checked = data.quiet.on;
    $('quiet-start').value = data.quiet.start;
    $('quiet-end').value = data.quiet.end;
  }

  const REPORT_IDS = ['r-on', 'r-daily', 'r-weekly', 'r-time', 'r-weekday', 'r-top'];
  let reportEdited = false;

  function renderReports() {
    const options = data.reports;
    $('r-on').checked = options.on;
    $('r-daily').checked = options.daily;
    $('r-weekly').checked = options.weekly;
    $('r-time').value = options.time;
    $('r-weekday').value = String(options.weekday);
    $('r-top').value = options.top;
    const list = $('r-channels');
    list.replaceChildren();
    const mail = data.channels.filter((channel) => channel.type === 'email');
    for (const channel of mail) {
      const wrap = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.dataset.channel = channel.id;
      box.checked = options.channels.includes(channel.id);
      wrap.append(box, ` ${channel.name}${channel.on ? '' : ' (off)'}`);
      list.append(wrap);
    }
    if (!mail.length) list.textContent = 'No email channel yet. Add one under Where to send.';
    const last = [data.reportState.lastDaily && `daily for ${data.reportState.lastDaily}`,
      data.reportState.lastWeekly && `weekly for the week ending ${data.reportState.lastWeekly}`].filter(Boolean);
    $('r-status').textContent = `${mail.length && !options.channels.length ? 'Nothing ticked sends to every email channel that is on. ' : ''}`
      + (last.length ? `Last sent: ${last.join('; ')}.` : 'Nothing sent yet.');
    $('r-test').disabled = !mail.some((channel) => channel.on);
  }

  function reportsForm() {
    const channels = [...$('r-channels').querySelectorAll('input[data-channel]')]
      .filter((box) => box.checked).map((box) => box.dataset.channel);
    return { on: $('r-on').checked, daily: $('r-daily').checked, weekly: $('r-weekly').checked,
      time: $('r-time').value, weekday: Number.parseInt($('r-weekday').value, 10),
      top: Number.parseInt($('r-top').value, 10), channels };
  }

  let driftEdited = false;

  function renderDrift() {
    $('d-on').checked = data.drift.on;
    $('d-files').value = data.drift.files.join('\n');
    const drifted = data.active.filter((line) => line.includes('since it was approved')).length;
    $('d-status').textContent = !data.drift.on ? 'Not watching.'
      : (drifted ? `${drifted} file${drifted === 1 ? '' : 's'} changed since approval.` : 'All watched files match what you approved.');
    $('d-accept').disabled = !data.drift.on;
  }

  function driftForm() {
    return { on: $('d-on').checked, files: $('d-files').value.split('\n').map((line) => line.trim()).filter(Boolean) };
  }

  function render(answer, saved = '') {
    data = answer;
    if (!edited || saved === 'all' || saved === 'settings') { renderSettings(); edited = false; }
    if (!reportEdited || saved === 'all' || saved === 'reports') { renderReports(); reportEdited = false; }
    if (!driftEdited || saved === 'all' || saved === 'drift') { renderDrift(); driftEdited = false; }
    const active = $('active');
    active.replaceChildren();
    for (const line of data.active.length ? data.active : ['Nothing wrong.']) {
      const item = document.createElement('li');
      item.textContent = line;
      active.append(item);
    }
    const body = $('channels').querySelector('tbody');
    body.replaceChildren();
    for (const channel of data.channels) {
      const row = document.createElement('tr');
      cell(row, channel.name);
      cell(row, data.types[channel.type] || channel.type);
      cell(row, channel.on ? 'Yes' : 'No');
      cell(row, channel.lastAt ? `${when(channel.lastAt)}: ${channel.lastError || 'sent'}` : 'Never');
      const tools = cell(row, '');
      tools.append(
        button('Test', (item) => void act({ action: 'test', channel: channel.id }, [item])),
        button('Edit', () => openEditor(channel)),
        button('Remove', (item) => {
          if (!window.confirm(`Remove the channel ${channel.name}?`)) return;
          const channels = data.channels.filter((other) => other.id !== channel.id).map(keep);
          void act({ action: 'save', settings: { channels, on: data.on && channels.some((other) => other.on) } }, [item]);
        }));
      body.append(row);
    }
    $('add').disabled = data.channels.length >= data.maxChannels;
    $('test-all').disabled = !data.channels.some((channel) => channel.on);
    const history = $('history').querySelector('tbody');
    history.replaceChildren();
    for (const entry of data.history) {
      const row = document.createElement('tr');
      cell(row, when(entry.at));
      const message = cell(row, '');
      for (const line of [entry.title, ...(entry.lines || [])]) {
        const part = document.createElement('div');
        part.textContent = line;
        message.append(part);
      }
      cell(row, (entry.sent || []).join(', '));
      cell(row, (entry.failed || []).join(', '));
      history.append(row);
    }
    if (!data.history.length) cell(history.insertRow(), 'No messages yet.').colSpan = 4;
  }

  function showFields() {
    const type = $('c-type').value;
    for (const group of $('editor').querySelectorAll('[data-for]')) {
      group.hidden = !group.dataset.for.split(' ').includes(type);
    }
  }

  function openEditor(channel) {
    editing = channel ? channel.id : '';
    const select = $('c-type');
    if (!select.options.length) {
      for (const [value, label] of Object.entries(data.types)) select.add(new Option(label, value));
    }
    $('editor').reset();
    $('editor-title').textContent = channel ? `Edit ${channel.name}` : 'New channel';
    select.value = channel ? channel.type : 'ntfy';
    select.disabled = Boolean(channel);
    $('c-name').value = channel ? channel.name : '';
    $('c-on').checked = channel ? channel.on : true;
    if (channel) {
      const values = { 'c-to': (channel.to || []).join(', '), 'c-from': channel.from, 'c-host': channel.host,
        'c-port': channel.port, 'c-security': channel.security, 'c-user': channel.user,
        'c-server': channel.server, 'c-topic': channel.topic, 'c-chat': channel.chat };
      for (const [id, value] of Object.entries(values)) if (value !== undefined) $(id).value = value;
    }
    showFields();
    $('editor').hidden = false;
    $('c-name').focus();
  }

  function editorChannel() {
    const type = $('c-type').value;
    const out = { type, name: $('c-name').value.trim(), on: $('c-on').checked };
    if (editing) out.id = editing;
    const text = (id) => $(id).value.trim();
    if (type === 'email') {
      Object.assign(out, { to: text('c-to'), from: text('c-from'), host: text('c-host'),
        port: Number.parseInt(text('c-port'), 10) || 0, security: $('c-security').value,
        user: text('c-user'), password: $('c-password').value });
    } else if (type === 'ntfy') {
      Object.assign(out, { server: text('c-server'), topic: text('c-topic'), token: text('c-ntoken') });
    } else if (type === 'telegram') {
      Object.assign(out, { token: text('c-ttoken'), chat: text('c-chat') });
    } else {
      out.url = text('c-url');
    }
    return out;
  }

  function settingsForm() {
    const events = {};
    for (const box of $('events').querySelectorAll('input[data-event]')) events[box.dataset.event] = box.checked;
    const thresholds = {};
    for (const name of THRESHOLDS) thresholds[name] = Number.parseInt($(name).value, 10);
    return { on: $('alerts-on').checked, events, thresholds,
      quiet: { on: $('quiet-on').checked, start: $('quiet-start').value, end: $('quiet-end').value } };
  }

  for (const id of ['alerts-on', 'quiet-on', 'quiet-start', 'quiet-end', 'events', ...THRESHOLDS]) {
    $(id).addEventListener('input', () => { edited = true; });
  }
  $('alerts-on').addEventListener('input', () => {
    if ($('alerts-on').checked) notice('Press Save to turn alerts on.', 'info');
  });
  for (const id of REPORT_IDS) $(id).addEventListener('input', () => { reportEdited = true; });
  $('r-channels').addEventListener('input', () => { reportEdited = true; });
  $('r-on').addEventListener('input', () => {
    if ($('r-on').checked) notice('Press Save to turn report email on.', 'info');
  });
  $('r-save').addEventListener('click', () => void act({ action: 'save', settings: { reports: reportsForm() } }, [$('r-save')]));
  $('r-test').addEventListener('click', () => void act({ action: 'reporttest' }, [$('r-test')]));
  for (const id of ['d-on', 'd-files']) $(id).addEventListener('input', () => { driftEdited = true; });
  $('d-save').addEventListener('click', () => void act({ action: 'save', settings: { drift: driftForm() } }, [$('d-save')]));
  $('d-accept').addEventListener('click', () => void act({ action: 'driftaccept' }, [$('d-accept')]));
  $('save').addEventListener('click', () => void act({ action: 'save', settings: settingsForm() }, [$('save')]));
  $('add').addEventListener('click', () => openEditor(null));
  $('test-all').addEventListener('click', () => void act({ action: 'test' }, [$('test-all')]));
  $('c-type').addEventListener('change', showFields);
  $('c-cancel').addEventListener('click', () => { $('editor').hidden = true; });
  $('editor').addEventListener('submit', async (event) => {
    event.preventDefault();
    const channel = editorChannel();
    const channels = data.channels.filter((other) => other.id !== editing).map(keep);
    if (editing) channels.splice(data.channels.findIndex((other) => other.id === editing), 0, channel);
    else channels.push(channel);
    if (await act({ action: 'save', settings: { channels } }, [$('c-save')])) {
      $('editor').reset();
      $('editor').hidden = true;
    }
  });

  call().then((answer) => render(answer, 'all')).catch((error) => notice(error.message));
})();
