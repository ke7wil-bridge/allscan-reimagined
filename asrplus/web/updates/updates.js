'use strict';
// Update all nodes page. Every value from the server is shown with textContent.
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

  // "Update now" and "Roll back" on a node's row. The server says whether each is possible and why not
  // (a plain sentence). The reason is shown as text under a disabled button, not only as a tooltip.
  function nodeActions(td, node, locked) {
    let saidLocked = false;   // the running-update sentence is shown once per row, not once per button
    const add = (field, label, ask, body) => {
      const info = node[field];
      if (!info || typeof info !== 'object') return;
      const wrap = make('div', `update-action is-${field === 'rollback' ? 'rollback' : 'update-now'}`);
      const button = make('button', '', label);
      button.type = 'button';
      button.setAttribute('aria-label', `${label}: ${node.label}`);
      const usable = info.available === true && !locked;
      button.disabled = !usable;
      button.addEventListener('click', () => {
        if (!usable || busy) return;
        if (confirm(ask(info))) act(body(info), field === 'rollback' ? `Rolling ${node.label} back.` : `Updating ${node.label}.`).catch(ignore);
      });
      wrap.append(button);
      let why = usable ? '' : (info.reason || '');
      if (!usable && !why && locked && !saidLocked) { why = 'An update or rollback is already running.'; saidLocked = true; }
      if (why) wrap.append(make('span', 'update-reason muted', why));
      td.append(wrap);
    };
    const target = view.offer && view.offer.ok ? view.offer.version : '';
    add('updateNow', 'Update now',
      () => `Update ${node.label} (node ${node.node}) now${target ? ` to ASR ${target}` : ''}? Only this node is updated; no other node is touched.`,
      () => ({ action: 'start', nodes: [node.id] }));
    add('rollback', 'Roll back',
      (info) => `Roll back ${node.label} (node ${node.node}) to ASR ${info.version}? ASR on this node goes back to ${info.version}. ASRPlus on the node stays as it is.`,
      (info) => ({ action: 'rollback', node: node.id, version: info.version }));
  }

  function renderNodes() {
    const byId = new Map(view.nodes.map((node) => [node.id, node]));
    const body = $('nodes').tBodies[0];
    body.replaceChildren();
    const locked = Boolean(view.run && ['running', 'paused', 'held'].includes(view.run.status));
    // An older master sends neither field: then there is no Actions column at all.
    const hasActions = view.nodes.some((node) => node.updateNow || node.rollback);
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
      if (hasActions && (node.updateNow || node.rollback)) {
        // Directly under the node's row, pinned to the left edge so a phone sees it without scrolling the table sideways.
        const extra = document.createElement('tr');
        extra.className = 'update-actions-row';
        const td = document.createElement('td');
        td.colSpan = row.cells.length;
        const inner = make('div', 'update-actions');
        nodeActions(inner, node, locked);
        td.append(inner);
        extra.append(td);
        body.append(extra);
      }
    });
    $('save-order').disabled = locked || !edited;
  }

  // ---- Rollout progress: one bar for the whole network and one per node, like ASR's own
  // updater window (bar, "Step N of M", running time, Complete or Failed). Every number comes
  // from the updater's own state; a page from an older master that has no progress fields
  // falls back to the plain text line.
  const NODE_WORDS = {
    pending: ['Waiting', 'waiting'], dispatched: ['Updating', 'current'], installing: ['Updating', 'current'],
    verifying: ['Settling', 'current'], done: ['Complete', 'complete'], current: ['Already up to date', 'complete'],
    skipped: ['Skipped', 'waiting'], excluded: ['Not taking part', 'waiting'], failed: ['Failed', 'failed'],
  };
  const RUN_WORDS = { running: 'Running', paused: 'Paused', held: 'Stopped, needs you', complete: 'Complete', cancelled: 'Cancelled' };
  let skew = 0;          // server clock minus this browser's clock, in seconds
  let lostContact = 0;   // epoch of the first failed refresh since the last good one

  const nowEpoch = () => Date.now() / 1000 + skew;
  function clock(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const sec = String(total % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
  }
  // A time since an epoch, hidden when the two clocks disagree badly.
  const since = (epoch) => (epoch && nowEpoch() - epoch >= -5 && nowEpoch() - epoch < 6 * 3600 ? clock(nowEpoch() - epoch) : '');

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function bar(percent, label) {
    const track = make('div', 'rollout-progress-bar');
    track.setAttribute('role', 'progressbar');
    track.setAttribute('aria-label', label);
    track.setAttribute('aria-valuemin', '0');
    track.setAttribute('aria-valuemax', '100');
    track.setAttribute('aria-valuenow', String(percent));
    const fill = make('span');
    fill.style.width = `${percent}%`;
    track.append(fill);
    return track;
  }

  function overall(run) {
    const items = run.nodes || [];
    const real = run.progress && Number.isFinite(run.progress.percent) ? run.progress : null;
    const finished = real ? real.finished : items.filter((n) => ['done', 'current', 'skipped', 'excluded'].includes(n.state)).length;
    const total = real ? real.nodes : items.length;
    const failed = real ? real.failed : items.filter((n) => n.state === 'failed').length;
    const percent = real ? real.percent : (total ? Math.round((finished / total) * 100) : 0);
    return { finished, total, failed, percent, done: run.status === 'complete', stopped: run.status === 'held' || failed > 0 };
  }

  // A run that is over (finished, cancelled) or stopped by a failure will not start the nodes it had not reached.
  const runIsOver = (run) => Boolean(run && (['complete', 'cancelled', 'held'].includes(run.status) || (run.nodes || []).some((n) => n.state === 'failed')));

  function nodeRow(item, rollback = false, over = false) {
    let [word, kind] = NODE_WORDS[item.state] || [item.stateText || item.state, 'waiting'];
    if (rollback && word === 'Updating') word = 'Rolling back';
    const neverRan = over && ['pending', 'skipped'].includes(item.state) && !(item.progress && item.progress.step > 0);
    if (neverRan) word = 'Not started';
    const p = item.progress && Number.isFinite(item.progress.percent) ? item.progress : null;
    const li = make('li', `run-node is-${kind}`);
    li.dataset.node = String(item.id || item.label);
    const head = make('div', 'run-node-head');
    head.append(make('strong', '', item.label), make('span', `run-node-state state-${kind}`, word));
    li.append(head);
    if (p) {
      const percent = kind === 'complete' ? 100 : p.percent;
      const detail = make('div', 'rollout-progress-summary');
      let text = neverRan ? 'Not started' : 'Waiting for its turn';
      if (kind === 'complete') text = 'All steps done';
      else if (p.stopped || kind === 'failed') text = `Stopped at step ${Math.max(1, p.step)} of ${p.steps}${p.label ? `: ${p.label}` : ''}`;
      else if (p.step > 0) text = `Step ${p.step} of ${p.steps}${p.label ? `: ${p.label}` : ''}`;
      detail.append(make('span', '', text));
      if (p.stepEpoch && kind === 'current') { const t = make('span', 'run-timer', ''); t.dataset.since = String(p.stepEpoch); t.dataset.prefix = 'This step: '; t.textContent = `This step: ${since(p.stepEpoch)}`; detail.append(t); }
      li.append(detail, bar(percent, `${item.label} update progress`));
      if (p.checkedEpoch && (kind === 'current' || kind === 'failed')) {
        const heard = make('div', 'run-heard muted', '');
        heard.dataset.since = String(p.checkedEpoch);
        heard.dataset.prefix = 'Node last answered ';
        heard.dataset.suffix = ' ago';
        const age = nowEpoch() - p.checkedEpoch;
        heard.textContent = `Node last answered ${since(p.checkedEpoch)} ago`;
        if (kind === 'current' && age > 120) heard.textContent += ' — it may be restarting; still waiting, not failed';
        li.append(heard);
      }
    }
    if (item.message) li.append(make('div', 'run-message muted', String(item.message).replace(/\brollout\b/gi, (w) => (w[0] === 'R' ? 'Update' : 'update'))));
    return li;
  }

  // While an update runs or is stopped needing attention, its panel moves to the top of the page (a phone should not scroll
  // past everything else to see it). Idle, it sits where it always did. It never moves while someone is typing in the page.
  const runSection = () => $('run-title').closest('section');
  const typing = () => { const a = document.activeElement; return Boolean(a && a.matches && a.matches('input, select, textarea') && !a.matches('input[type="checkbox"]')); };
  function placeProgress(active) {
    const section = runSection();
    const home = $('log-title').closest('section');
    const first = document.querySelector('main > section');
    const wantTop = active;
    const isTop = section === first;
    if (wantTop === isTop || typing()) return;
    if (wantTop) first.before(section); else home.before(section);
  }
  document.addEventListener('focusout', () => { if (view) setTimeout(() => placeProgress(Boolean(view.run && ['running', 'paused', 'held'].includes(view.run.status))), 0); });

  function renderRun() {
    const run = view.run;
    const list = $('run-nodes');
    const box = $('run-progress');
    list.replaceChildren();
    box.replaceChildren();
    const active = Boolean(run && ['running', 'paused', 'held'].includes(run.status));
    if (run) {
      const rollback = run.kind === 'rollback';   // a missing kind is an update
      $('run-state').textContent = `${rollback ? 'Roll back to ASR' : 'ASR'} ${run.target.version}, started ${when(run.startedEpoch)}` + (run.reason ? `. ${run.reason}` : '');
      $('run-state').className = run.status === 'held' ? 'state-error' : 'muted';
      const sum = overall(run);
      const kind = sum.done && !sum.failed ? 'is-complete' : sum.stopped ? 'is-failed' : '';
      const wrap = make('div', `rollout-progress ${kind}`);
      const head = make('div', 'rollout-progress-summary');
      head.append(make('span', '', `${RUN_WORDS[run.status] || run.status}: ${sum.finished} of ${sum.total} node${sum.total === 1 ? '' : 's'} done${sum.failed ? `, ${sum.failed} failed` : ''}`));
      const t = make('span', 'run-timer', '');
      if (run.startedEpoch) {
        if (run.finishedEpoch) t.textContent = `Time: ${clock(run.finishedEpoch - run.startedEpoch)}`;
        else { t.dataset.since = String(run.startedEpoch); t.dataset.prefix = 'Time: '; t.textContent = `Time: ${since(run.startedEpoch)}`; }
      }
      head.append(t);
      wrap.append(head, bar(run.status === 'complete' && !sum.failed ? 100 : sum.percent, 'Overall update progress'));
      if (lostContact) wrap.append(make('div', 'state-warn run-lost', 'Lost contact with this page\'s server for a moment. Showing the last known progress and trying again; nothing has been marked failed.'));
      box.append(wrap);
      run.nodes.forEach((node) => list.append(nodeRow(node, rollback, runIsOver(run))));
    } else {
      $('run-state').textContent = 'No update yet.';
      $('run-state').className = 'muted';
    }
    placeProgress(active);
    $('start').hidden = active;
    $('start').disabled = !view.enabled || !(view.offer && view.offer.ok) || edited;
    $('pause').hidden = !active || run.status !== 'running';
    $('resume').hidden = !active || run.status === 'running';
    $('resume').textContent = active && run.status === 'held' ? 'Try this node again' : 'Resume';
    $('skip').hidden = !active || run.status !== 'held';
    $('cancel').hidden = !active;
  }

  // Running clocks tick every second without asking the server again.
  setInterval(() => {
    document.querySelectorAll('#run-progress [data-since], #run-nodes [data-since]').forEach((node) => {
      const text = since(Number(node.dataset.since));
      if (text) node.textContent = `${node.dataset.prefix || ''}${text}${node.dataset.suffix || ''}`;
    });
  }, 1000);

  function render(data) {
    view = data;
    if (data.generatedEpoch) skew = data.generatedEpoch - Date.now() / 1000;
    lostContact = 0;
    if (!edited) {
      order = view.nodes.map((node) => ({ id: node.id, included: node.included }));
    }
    $('switch-state').textContent = view.blockedBy
      ? 'Another update system already manages this network, so rolling updates stay off here.'
      : view.enabled ? 'On. Nothing happens until you start an update.' : 'Off. Turn it on to update nodes from here.';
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
      const [text, title] = journalLine(row);
      item.textContent = `${when(row.epoch)}: ${text}`;
      if (title) item.title = title;
      log.append(item);
    });
    schedule();
  }

  // One plain line for a journal entry: the node's name instead of its id, no internal words or update ids
  // (those go in the hover title). An event this page does not know still reads as words.
  function nodeName(id) {
    const known = (view.nodes || []).find((node) => node.id === id)
      || ((view.run && view.run.nodes) || []).find((node) => node.id === id);
    if (known && known.label) return known.label;
    return id ? `node ${String(id).replace(/^n(?=\d)/, '')}` : 'a node';
  }
  function journalLine(row) {
    const event = String(row.event || '');
    const name = nodeName(row.node);
    const detail = String(row.detail || '');
    const internal = /^\d{8}-\d{6}-[0-9a-f]+$/.test(detail);   // an update id
    const known = {
      'rollout-started': () => `Update started${detail ? ` to ${detail}` : ''}`,
      'rollout-cancelled': () => 'Update cancelled',
      'rollout-complete': () => 'Update finished',
      'rollout-held': () => `Update stopped${detail ? `: ${detail}` : ''}`,
      cancel: () => `Cancel recorded for ${name}`,
      dispatched: () => `Update sent to ${name}`,
      installing: () => `${name} is installing the update`,
      verifying: () => `${name} is settling after the update`,
      installed: () => `Installed ${detail || 'the update'} on ${name}`,
      'rollback-started': () => `Rolling back ${name}${detail ? ` (${detail})` : ''}`,
      'rolled-back': () => `Rolled back ${name}${detail ? ` to ${detail}` : ''}`,
    };
    if (known[event]) return [known[event](), internal ? detail : ''];
    const words = event.replace(/^rollout-/, 'update-').replace(/[-_]+/g, ' ').trim() || 'Something happened';
    const text = words.charAt(0).toUpperCase() + words.slice(1);
    return [`${text}${row.node ? ` (${name})` : ''}${detail && !internal ? `: ${detail}` : ''}`, internal ? detail : ''];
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
      if ($('notice').className === 'error') notice('');
    } catch (error) {
      notice(error.message);
      // Keep showing the last progress; a brief loss of contact is not a failed update.
      if (view) {
        lostContact = lostContact || nowEpoch();
        renderRun();
      }
      const running = view && view.run && ['running', 'paused', 'held'].includes(view.run.status);
      timer = setTimeout(refresh, running ? 3000 : 15000);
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
    if (confirm('Start updating the ticked nodes, one at a time, in this order?')) act({ action: 'start' }, 'Update started.').catch(ignore);
  });
  ['pause', 'resume', 'skip'].forEach((name) => $(name).addEventListener('click', () => act({ action: name }).catch(ignore)));
  $('cancel').addEventListener('click', () => {
    if (confirm('Cancel this update? Nodes already updated stay updated.')) act({ action: 'cancel' }, 'Update cancelled.').catch(ignore);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh().catch(ignore); });
  refresh().catch(ignore);
})();
