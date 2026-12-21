'use strict';
(() => {
  const notice = document.getElementById('backup-notice');
  const table = document.getElementById('backup-nodes');
  if (!table) return;
  async function request(body) {
    const options = {credentials: 'same-origin', cache: 'no-store'};
    if (body) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control'};
      options.body = JSON.stringify(body);
    }
    const data = await (await fetch('api.php', options)).json();
    if (!data.ok) throw new Error(data.error || 'Backup settings are unavailable.');
    return data;
  }
  function render(data) {
    const rows = table.tBodies[0];
    rows.replaceChildren();
    data.nodes.forEach(node => {
      const row = rows.insertRow();
      row.insertCell().textContent = `${node.label} (${node.node})${node.controller ? ' · Master' : ''}`;
      const toggle = document.createElement('input');
      toggle.type = 'checkbox';
      toggle.checked = node.enabled;
      toggle.setAttribute('aria-label', `Automatic backups on ${node.label}`);
      row.insertCell().append(toggle);
      row.insertCell().textContent = `${String(node.hour).padStart(2, '0')}:00`;
      row.insertCell().textContent = String(node.keep);
      row.insertCell().textContent = node.settings;
      const cell = row.insertCell();
      const restore = document.createElement('button');
      restore.type = 'button';
      restore.textContent = 'Restore settings';
      restore.disabled = !node.enabled;
      restore.title = node.enabled ? '' : 'Turn automatic backups on first.';
      cell.append(restore);
      let pick = null;
      if (node.controller && node.enabled && node.copies && node.copies.length) {
        pick = document.createElement('select');
        pick.setAttribute('aria-label', `Backup to restore on ${node.label}`);
        node.copies.forEach(copy => pick.add(new Option(copy.label, copy.id)));
        cell.prepend(pick, ' ');
      }
      restore.addEventListener('click', async () => {
        const which = pick ? `the backup from ${pick.selectedOptions[0].text}` : 'the newest backup';
        if (!window.confirm(`Restore ${node.label} from ${which}? Its current settings will be replaced. A safety copy is saved first, and everything is put back if the restore fails.`)) return;
        table.querySelectorAll('input,button,select').forEach(item => item.disabled = true);
        try {
          const body = {action: 'restore', node: node.id};
          if (pick) body.backup = pick.value;
          const result = await request(body);
          render(result);
          notice.textContent = result.message;
        } catch (error) {
          notice.textContent = error.message;
        } finally {
          table.querySelectorAll('input,button,select').forEach(item => item.disabled = false);
          restore.disabled = !node.enabled;
        }
      });
      toggle.addEventListener('change', async () => {
        table.querySelectorAll('input').forEach(input => input.disabled = true);
        try {
          const result = await request({action: 'save', node: node.id, enabled: toggle.checked});
          render(result);
          notice.textContent = result.message;
        } catch (error) {
          toggle.checked = node.enabled;
          notice.textContent = error.message;
        } finally {
          table.querySelectorAll('input').forEach(input => input.disabled = false);
        }
      });
    });
  }
  const verifyButton = document.getElementById('backup-verify');
  if (verifyButton) verifyButton.addEventListener('click', async () => {
    verifyButton.disabled = true;
    try {
      const result = await request({action: 'verify'});
      render(result);
      notice.textContent = result.message;
      const light = document.getElementById('backup-verify-light');
      if (light) light.textContent = result.message;
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      verifyButton.disabled = false;
    }
  });
  request().then(render).catch(error => { notice.textContent = error.message; });
})();
