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
  request().then(render).catch(error => { notice.textContent = error.message; });
})();
