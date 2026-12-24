'use strict';
// Schedules page. Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  const notice = (text, kind = 'error') => Object.assign($('notice'), { className: kind, textContent: text || '' });
  const cell = (row, text) => {
    const td = Object.assign(document.createElement('td'), { textContent: text });
    row.append(td);
    return td;
  };

  async function call(body) {
    const init = body ? {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' },
      body: JSON.stringify(body),
    } : {};
    const response = await fetch('api.php', { credentials: 'same-origin', cache: 'no-store', ...init });
    const data = await response.json().catch(() => ({ ok: false, error: 'The server gave no answer.' }));
    if (!data.ok) throw new Error(data.error || 'Request failed.');
    return data;
  }

  let busy = false;
  let shareEdited = false;

  async function act(body, buttons) {
    if (busy) return false;
    busy = true;
    buttons.forEach((button) => { button.disabled = true; });
    try {
      const data = await call(body);
      render(data);
      notice(data.message || 'Done.', 'info');
      return true;
    } catch (error) {
      notice(error.message);
      return false;
    } finally {
      busy = false;
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  function nodeNote(node) {
    if (node.controller) return '';
    if (!node.allowed) return 'This node does not accept schedule changes.';
    if (!node.online) return 'Not reporting right now.';
    if (node.settings === 'failed' || node.settings === 'drift') return 'Settings problem on this node.';
    if (node.settings !== 'applied') return 'Settings are on the way. Its list shows after it reports.';
    return '';
  }

  const SCHEDULE = { active: 'Running', paused: 'Paused', mixed: 'Partly paused', empty: 'No jobs', missing: 'File missing' };

  function button(node, label, kind, name, op, confirmText) {
    const el = document.createElement('button');
    el.type = 'button';
    el.textContent = label;
    el.addEventListener('click', () => {
      if (confirmText && !window.confirm(confirmText)) return;
      void act({ action: 'act', node: node.id, kind, name, op }, [el]);
    });
    return el;
  }

  const LENGTHS = [['pause', 'Until I resume'], ['pause-30', '30 minutes'], ['pause-60', '1 hour'],
    ['pause-240', '4 hours'], ['pause-720', '12 hours'], ['pause-1440', '24 hours']];

  // Pause, with a length to choose when the node can end a pause by itself.
  function pauseControls(node, kind, name, untimed) {
    const length = document.createElement('select');
    length.setAttribute('aria-label', `How long to pause ${name} on ${node.label}`);
    for (const [op, label] of LENGTHS) length.append(new Option(label, op));
    const el = document.createElement('button');
    el.type = 'button';
    el.textContent = 'Pause';
    el.addEventListener('click', () => {
      const span = length.value === 'pause' ? untimed : ` for ${length.selectedOptions[0].text}`;
      if (!window.confirm(`Pause ${name} on ${node.label}${span}?`)) return;
      void act({ action: 'act', node: node.id, kind, name, op: length.value }, [el]);
    });
    return node.scheduleControl.timed ? [length, el] : [el];
  }

  const until = (row) => (row.until ? ` until ${new Date(row.until * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })}` : '');

  function table(headings) {
    const wrap = document.createElement('div');
    wrap.className = 'table-wrap';
    const el = document.createElement('table');
    const head = document.createElement('tr');
    for (const text of headings) {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = text;
      head.append(th);
    }
    el.append(document.createElement('thead'), document.createElement('tbody'));
    el.tHead.append(head);
    wrap.append(el);
    return { wrap, body: el.tBodies[0] };
  }

  function render(data) {
    if (!shareEdited) $('share-on').checked = data.on;
    const host = $('nodes');
    host.replaceChildren();
    if (!data.on) return;
    for (const node of data.nodes) {
      const panel = document.createElement('section');
      panel.className = 'panel';
      const title = document.createElement('h2');
      title.textContent = `${node.label} (${node.node})`;
      panel.append(title);
      const note = nodeNote(node);
      const sc = node.scheduleControl;
      if (note || !sc) {
        const p = document.createElement('p');
        p.className = 'muted';
        p.textContent = note || 'No report yet.';
        panel.append(p);
      }
      if (sc) {
        if (sc.problem) {
          const p = document.createElement('p');
          p.className = 'muted';
          p.textContent = sc.problem;
          panel.append(p);
        }
        if (!sc.schedules.length && !sc.timers.length) {
          const p = document.createElement('p');
          p.className = 'muted';
          p.textContent = 'This node lists no schedules or timers. Its operator lists them with asrplus-schedules allow.';
          panel.append(p);
        }
        if (sc.schedules.length) {
          const t = table(['Schedule', 'State', 'Jobs', '']);
          for (const row of sc.schedules) {
            const tr = document.createElement('tr');
            cell(tr, row.name);
            cell(tr, (SCHEDULE[row.state] || row.state) + until(row));
            cell(tr, String(row.jobs));
            const actions = cell(tr, '');
            if (row.state !== 'missing' && row.state !== 'empty') {
              actions.append(...pauseControls(node, 'schedule', row.name, ''),
                button(node, 'Resume', 'schedule', row.name, 'resume', ''));
            }
            t.body.append(tr);
          }
          panel.append(t.wrap);
        }
        if (sc.timers.length) {
          const t = table(['Timer', 'Starts at boot', 'Now', 'Next run', 'Last run', '']);
          for (const row of sc.timers) {
            const tr = document.createElement('tr');
            cell(tr, row.unit);
            cell(tr, row.found ? (row.enabled ? 'Yes' : 'No') : 'Not found');
            cell(tr, row.active ? 'Running' : `Stopped${until(row)}`);
            cell(tr, row.next || '-');
            cell(tr, row.last || '-');
            const actions = cell(tr, '');
            if (row.found) {
              actions.append(
                ...pauseControls(node, 'timer', row.unit, ' until it restarts'),
                button(node, 'Resume', 'timer', row.unit, 'resume', ''),
                button(node, row.enabled ? 'Disable' : 'Enable', 'timer', row.unit, row.enabled ? 'disable' : 'enable',
                  row.enabled ? `Disable ${row.unit} on ${node.label}? It stops now and will not start at boot.` : ''));
            }
            t.body.append(tr);
          }
          panel.append(t.wrap);
        }
      }
      host.append(panel);
    }
  }

  $('share-on').addEventListener('input', () => { shareEdited = true; });
  $('share-save').addEventListener('click', async () => {
    if (await act({ action: 'save', on: $('share-on').checked }, [$('share-save')])) shareEdited = false;
  });

  call().then(render).catch((error) => notice(error.message));
})();
