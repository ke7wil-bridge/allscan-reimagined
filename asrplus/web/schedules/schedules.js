'use strict';
// Schedules page. Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  let busy = false;
  let shareEdited = false;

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

  function cell(row, text) {
    const td = document.createElement('td');
    td.textContent = text;
    row.append(td);
    return td;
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
            cell(tr, SCHEDULE[row.state] || row.state);
            cell(tr, String(row.jobs));
            const actions = cell(tr, '');
            if (row.state !== 'missing' && row.state !== 'empty') {
              actions.append(button(node, 'Pause', 'schedule', row.name, 'pause', `Pause ${row.name} on ${node.label}?`),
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
            cell(tr, row.active ? 'Running' : 'Stopped');
            cell(tr, row.next || '-');
            cell(tr, row.last || '-');
            const actions = cell(tr, '');
            if (row.found) {
              actions.append(
                button(node, 'Pause', 'timer', row.unit, 'pause', `Pause ${row.unit} on ${node.label} until it restarts?`),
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
