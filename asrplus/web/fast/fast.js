'use strict';
// Live talker updates switch (on the Updates page). Every value from the server is shown with textContent.
(() => {
  const $ = (id) => document.getElementById(id);
  let busy = false;
  let edited = false;
  let timer = 0;

  async function call(body) {
    const options = { credentials: 'same-origin', cache: 'no-store' };
    if (body) {
      options.method = 'POST';
      options.headers = { 'Content-Type': 'application/json', 'X-ASRPlus-Requested-With': 'control' };
      options.body = JSON.stringify(body);
    }
    const response = await fetch('../fast/api.php', options);
    let data;
    try { data = await response.json(); } catch { data = { ok: false, error: 'The server gave no answer.' }; }
    if (!data.ok) throw new Error(data.error || 'Request failed.');
    return data;
  }

  function render(data, message = '') {
    if (!edited) $('fast-on').checked = data.on;
    const live = data.nodes.filter((node) => node.live).length;
    $('fast-status').textContent = message || (!data.on ? 'Off. The dashboard uses the normal status requests.'
      : `On. ${live} of ${data.nodes.length} node${data.nodes.length === 1 ? '' : 's'} sending live talker updates right now.`);
  }

  async function refresh() {
    clearTimeout(timer);
    try { render(await call(null)); } catch (error) { $('fast-status').textContent = error.message; }
    timer = setTimeout(refresh, 10000);
  }

  $('fast-on').addEventListener('input', () => { edited = true; });
  $('fast-save').addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    $('fast-save').disabled = true;
    try {
      const data = await call({ action: 'save', on: $('fast-on').checked });
      edited = false;
      render(data, data.message);
    } catch (error) {
      $('fast-status').textContent = error.message;
    } finally {
      busy = false;
      $('fast-save').disabled = false;
    }
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh().catch(() => {}); });
  refresh().catch(() => {});
})();
