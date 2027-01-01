'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let busy = false;
  let data = null;
  function elem(tag, value, parent) {
    const node = document.createElement(tag);
    if (value !== null) node.textContent = value;
    if (parent) parent.append(node);
    return node;
  }
  function notice(message, kind = 'error') {
    const box = $('notice');
    box.className = kind;
    box.textContent = message || '';
  }
  async function call(body) {
    const options = { credentials: 'same-origin', cache: 'no-store' };
    if (body) Object.assign(options, { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' },
      body: JSON.stringify(body) });
    const response = await fetch('api.php', options);
    const result = await response.json();
    if (!result.ok) throw new Error(result.error || 'Request failed.');
    return result;
  }
  function button(parent, text, action) {
    const btn = elem('button', text, parent);
    btn.type = 'button';
    btn.addEventListener('click', action);
    return btn;
  }
  function desc(row) {
    if (!row) return 'Not present (remove this entry)';
    return [row.label, row.description, row.color, 'Link mode ' + row.mode].filter(Boolean).join(' · ');
  }
  const statuses = {'in sync': 'In sync', pending: 'Waiting for synchronization',
    differs: 'Favorites differ — review below', offline: 'Not reporting — nothing will be overwritten',
    unavailable: 'Favorites unavailable', off: 'Off'};
  function reconciliation(parent, hub) {
    const view = hub.preview;
    elem('p', 'Keep the master’s list, keep this hub’s list, or merge individual entries. Changes to the master may also sync to other hubs.', parent);
    const tableWrap = elem('div', null, parent); tableWrap.className = 'table-wrap';
    const table = elem('table', null, tableWrap);
    const header = elem('tr', null, elem('thead', null, table));
    for (const label of ['Node', 'Master', hub.label, 'Merge choice']) elem('th', label, header);
    const rows = elem('tbody', null, table);
    const choices = [];
    for (const row of view.differences) {
      const tr = elem('tr', null, rows);
      elem('td', row.node, tr); elem('td', desc(row.master), tr); elem('td', desc(row.member), tr);
      const select = elem('select', null, elem('td', null, tr));
      select.setAttribute('aria-label', 'Merge choice for ' + row.node);
      for (const [value, label] of [['', 'Choose'], ['master', 'Master'], ['member', hub.label]]) {
        const option = elem('option', label, select); option.value = value;
      }
      choices.push([row.node, select]);
    }
    const orderLabel = elem('label', 'List order ', parent);
    const order = elem('select', null, orderLabel);
    for (const [value, label] of [['master', 'Master’s order'], ['member', hub.label + '’s order']]) {
      const option = elem('option', label, order); option.value = value;
    }
    if (view.orderDiffers) {
      elem('p', 'Master order: ' + (view.masterOrder.join(', ') || 'Empty'), parent);
      elem('p', hub.label + ' order: ' + (view.memberOrder.join(', ') || 'Empty'), parent);
    }
    const actions = elem('div', null, parent); actions.className = 'updates-row';
    function resolve(choice) {
      const body = {action:'resolve', hub:hub.id, token:view.token, choice};
      if (choice === 'merge') {
        if (choices.some(([,select]) => !select.value)) { notice('Choose a side for each differing favorite.'); return; }
        body.selections = Object.fromEntries(choices.map(([key,select]) => [key,select.value]));
        body.order = order.value;
      }
      if (window.confirm('Apply this Favorites decision for ' + hub.label + '?')) void run(body);
    }
    button(actions, 'Keep master’s list', () => resolve('master'));
    button(actions, 'Keep hub’s list', () => resolve('member'));
    button(actions, 'Merge', () => resolve('merge'));
  }
  function render(result) {
    data = result;
    $('share-on').checked = result.on;
    const hubs = $('hubs'); hubs.replaceChildren();
    if (result.error) notice(result.error);
    if (!result.on) { elem('p', 'Sharing is off. Each hub manages its own list.', hubs); return; }
    if (!result.nodes.length) { elem('p', 'No members are reporting Favorites.', hubs); return; }
    for (const hub of result.nodes) {
      const section = elem('section', null, hubs); section.className = 'panel';
      elem('h3', hub.label, section);
      elem('p', statuses[hub.status] || 'Unknown status', section);
      if (hub.error) elem('p', hub.error, section);
      if (hub.preview) reconciliation(section, hub);
    }
  }
  async function run(body) {
    if (busy) return;
    busy = true; $('share-on').disabled = true; $('refresh').disabled = true;
    try { if (body) notice(''); render(await call(body)); }   // the 5-second refresh must not wipe an error the person has not read yet
    catch (error) { notice(error.message || 'Request failed.'); if (data) $('share-on').checked = data.on; }
    finally { busy = false; $('share-on').disabled = !data; $('refresh').disabled = false; }
  }
  $('share-on').addEventListener('change', () => run({action:'toggle', on:$('share-on').checked}));
  $('refresh').addEventListener('click', () => run());
  void run();
  // Do not discard choices while a reconciliation is being reviewed.
  window.setInterval(() => { if (data && !data.nodes.some(hub => hub.preview)) void run(); }, 5000);
})();
