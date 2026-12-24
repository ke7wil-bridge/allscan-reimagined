'use strict';
// Rolling updates page. Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  let view = null;
  let order = [];       // [{id, included}] as edited on the page
  let edited = false;
  let timer = 0;
  let busy = false;

  const zone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch { return 'UTC'; } };
  const when = (epoch) => epoch ? new Date(epoch * 1000).toLocaleString() : '';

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

  async function act(body, done) {
    if (busy) return;
    busy = true;
    try {
      render(await call(body));
      notice(done || '', 'info');
      return true;
    } catch (error) {
      notice(error.message);
      return false;
    } finally {
      busy = false;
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
    if (!node.online) return ['Not reporting', 'state-warn'];
    if (node.included && !node.accepting) return [node.acceptNote || 'Settings pending', 'state-warn'];
    if (node.needsUpdate) return ['Update available', 'state-warn'];
    if (node.asrVersion && view.offer && view.offer.ok) return ['Up to date', 'state-ok'];
    return ['', ''];
  }

  function renderNodes() {
    const byId = new Map(view.nodes.map((node) => [node.id, node]));
    const body = $('nodes').tBodies[0];
    body.replaceChildren();
    const locked = Boolean(view.run && ['running', 'paused', 'held'].includes(view.run.status));
    order.forEach((entry, index) => {
      const node = byId.get(entry.id);
      if (!node) return;
      const row = document.createElement('tr');
      cell(row, entry.included ? String(order.filter((item, i) => item.included && i <= index).length) : '–', 'num');
      const include = document.createElement('input');
      include.type = 'checkbox';
      include.checked = entry.included;
      include.disabled = locked;
      include.setAttribute('aria-label', `Include ${node.label}`);
      include.addEventListener('change', () => { entry.included = include.checked; edited = true; renderNodes(); });
      cell(row, '').append(include);
      cell(row, `${node.label} (${node.node})${node.controller ? ' · master' : ''}`);
      cell(row, node.asrVersion || '?');
      cell(row, node.asrplusVersion ? node.asrplusVersion + (node.asrplusManaged === 'adopted' ? ' (adopted)' : '') : '?');
      const light = node.light || { state: 'unknown', text: 'Not known yet' };
      const lightCell = cell(row, '');
      const dot = document.createElement('span');
      dot.className = `update-light light-${/^[a-z]+$/.test(light.state) ? light.state : 'unknown'}`;
      dot.setAttribute('role', 'img');
      dot.setAttribute('aria-label', light.text);
      dot.title = light.text;
      lightCell.append(dot, document.createTextNode(` ${light.text}`));
      const [text, className] = nodeState(node);
      cell(row, text, className);
      const move = cell(row, '', 'move');
      [['↑', -1, 'up'], ['↓', 1, 'down']].forEach(([label, step, word]) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = label;
        button.setAttribute('aria-label', `Move ${node.label} ${word}`);
        button.disabled = locked || index + step < 0 || index + step >= order.length;
        button.addEventListener('click', () => {
          [order[index], order[index + step]] = [order[index + step], order[index]];
          edited = true;
          renderNodes();
        });
        move.append(button);
      });
      body.append(row);
    });
    $('save-order').disabled = locked || !edited;
  }

  function renderRun() {
    const run = view.run;
    const list = $('run-nodes');
    list.replaceChildren();
    const active = Boolean(run && ['running', 'paused', 'held'].includes(run.status));
    if (run) {
      const words = { running: 'Running', paused: 'Paused', held: 'Stopped, needs you', complete: 'Finished', cancelled: 'Cancelled' };
      $('run-state').textContent = `${words[run.status] || run.status}: ASR ${run.target.version}, started ${when(run.startedEpoch)}`
        + (run.reason ? `. ${run.reason}` : '');
      $('run-state').className = run.status === 'held' ? 'state-error' : 'muted';
      run.nodes.forEach((node) => {
        const item = document.createElement('li');
        item.textContent = `${node.label}: ${node.stateText}${node.message ? ` (${node.message})` : ''}`;
        list.append(item);
      });
    } else {
      $('run-state').textContent = 'No rollout yet.';
      $('run-state').className = 'muted';
    }
    $('start').hidden = active;
    $('start').disabled = !view.enabled || !(view.offer && view.offer.ok) || edited;
    $('pause').hidden = !active || run.status !== 'running';
    $('resume').hidden = !active || run.status === 'running';
    $('resume').textContent = active && run.status === 'held' ? 'Try this node again' : 'Resume';
    $('skip').hidden = !active || run.status !== 'held';
    $('cancel').hidden = !active;
  }

  function render(data) {
    view = data;
    if (!edited) {
      order = view.nodes.map((node) => ({ id: node.id, included: node.included }));
    }
    $('switch-state').textContent = view.blockedBy
      ? 'Another update system already manages this network, so rolling updates stay off here.'
      : view.enabled ? 'On. Nothing happens until you start a rollout.' : 'Off. Turn it on to update nodes from here.';
    $('switch').textContent = view.enabled ? 'Turn off' : 'Turn on';
    $('switch').disabled = Boolean(view.blockedBy) && !view.enabled;
    $('check').disabled = false;
    const offer = view.offer || {};
    $('release').textContent = offer.ok
      ? `Newest ${view.channel === 'preview' ? '' : 'final '}ASR release: ${offer.version} (checked ${when(offer.checkedEpoch)}, ${offer.checkSeconds}s)`
      : offer.error ? `Release check failed: ${offer.error}` : 'No release check yet.';
    const win = view.window;
    if (document.activeElement === null || !$('window-title').parentElement.contains(document.activeElement)) {
      $('anytime').checked = !win;
      if (win) {
        $('window-start').value = win.start;
        $('window-end').value = win.end;
        $('window-zone').value = win.timezone;
      } else if (!$('window-zone').value) {
        $('window-zone').value = zone();
      }
      $('grace').value = String(view.graceSeconds);
      if (!$('grace').value) $('grace').value = '300';
      $('channel').value = view.channel === 'preview' ? 'preview' : 'final';
    }
    windowInputs();
    $('save-window').disabled = false;
    renderNodes();
    renderRun();
    const log = $('log');
    log.replaceChildren();
    (view.journal || []).slice(0, 15).forEach((row) => {
      const item = document.createElement('li');
      item.textContent = `${when(row.epoch)}: ${row.event}${row.node ? ` · ${row.node}` : ''}${row.detail ? ` · ${row.detail}` : ''}`;
      log.append(item);
    });
    schedule();
  }

  function windowInputs() {
    ['window-start', 'window-end', 'window-zone'].forEach((id) => { $(id).disabled = $('anytime').checked; });
  }

  function schedule() {
    clearTimeout(timer);
    const active = view && view.run && view.run.status === 'running';
    timer = setTimeout(refresh, active ? 3000 : 15000);
  }

  const ignore = () => {}; // act() and refresh() already show their own errors on the page

  async function refresh() {
    if (document.hidden) { schedule(); return; }
    try {
      render(await call(null));
    } catch (error) {
      notice(error.message);
      timer = setTimeout(refresh, 15000);
    }
  }

  $('switch').addEventListener('click', () => act({ action: view.enabled ? 'disable' : 'enable' }).catch(ignore));
  $('check').addEventListener('click', () => act({ action: 'check' }, 'Release checked.').catch(ignore));
  $('save-order').addEventListener('click', () => {
    const chosen = order.filter((item) => item.included).map((item) => item.id);
    act({ action: 'order', order: chosen }, 'Order saved. Members get their new settings within seconds.')
      .then((saved) => { if (saved) { edited = false; render(view); } })
      .catch(ignore);
  });
  $('save-window').addEventListener('click', () => {
    const range = $('anytime').checked ? null
      : { start: $('window-start').value, end: $('window-end').value, timezone: $('window-zone').value.trim() };
    act({ action: 'window', window: range, graceSeconds: Number($('grace').value), channel: $('channel').value }, 'Saved.').catch(ignore);
  });
  $('anytime').addEventListener('change', windowInputs);
  $('start').addEventListener('click', () => {
    if (confirm('Start updating the ticked nodes, one at a time, in this order?')) act({ action: 'start' }, 'Rollout started.').catch(ignore);
  });
  ['pause', 'resume', 'skip'].forEach((name) => $(name).addEventListener('click', () => act({ action: name }).catch(ignore)));
  $('cancel').addEventListener('click', () => {
    if (confirm('Cancel this rollout? Nodes already updated stay updated.')) act({ action: 'cancel' }, 'Rollout cancelled.').catch(ignore);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh().catch(ignore); });
  refresh().catch(ignore);
})();
