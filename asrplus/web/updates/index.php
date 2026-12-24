<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('updates/', 'Updates', 'Update ASR, and ASRPlus with it, on every node in the order you choose', 'Updates need an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="switch-title">
    <h2 id="switch-title">Rolling updates</h2>
    <p id="switch-state" class="muted">Loading…</p>
    <div class="updates-row">
      <button id="switch" type="button" disabled>Turn on</button>
      <span id="release" class="muted"></span>
      <button id="check" type="button" disabled>Check for a new release</button>
    </div>
  </section>
  <section class="panel" aria-labelledby="order-title">
    <h2 id="order-title">Nodes and order</h2>
    <p class="muted">Ticked nodes are updated one at a time, top to bottom (the master first by default). Each must finish and settle before the next starts.</p>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Order</th><th scope="col">Include</th><th scope="col">Node</th><th scope="col">ASR</th><th scope="col">ASRPlus</th><th scope="col">Update light</th><th scope="col">State</th><th scope="col"><span class="visually-hidden">Move</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
    <div class="updates-row"><button id="save-order" type="button" disabled>Save order</button></div>
  </section>
  <section class="panel" aria-labelledby="window-title">
    <h2 id="window-title">When</h2>
    <div class="updates-row">
      <label><input id="anytime" type="checkbox"> Any time</label>
      <label>From <input id="window-start" type="time" value="15:00"></label>
      <label>To <input id="window-end" type="time" value="16:00"></label>
      <label>Time zone <input id="window-zone" type="text" maxlength="64" spellcheck="false"></label>
      <label>Settle each node for
        <select id="grace"><option value="60">1 minute</option><option value="120">2 minutes</option><option value="300">5 minutes</option><option value="600">10 minutes</option></select>
      </label>
      <label>Releases
        <select id="channel"><option value="final">Final releases only</option><option value="preview">Include beta and release candidates</option></select>
      </label>
      <button id="save-window" type="button" disabled>Save</button>
    </div>
    <p class="muted">A new node only starts inside the window. Traffic never holds an update: only the node's web page restarts.</p>
  </section>
  <section class="panel" aria-labelledby="run-title">
    <h2 id="run-title">Rollout</h2>
    <p id="run-state" class="muted">No rollout yet.</p>
    <ol id="run-nodes" class="run-nodes"></ol>
    <div class="updates-row">
      <button id="start" type="button" disabled>Start rollout</button>
      <button id="pause" type="button" hidden>Pause</button>
      <button id="resume" type="button" hidden>Resume</button>
      <button id="skip" type="button" hidden>Skip this node</button>
      <button id="cancel" type="button" hidden>Cancel rollout</button>
    </div>
  </section>
  <section class="panel" aria-labelledby="log-title">
    <h2 id="log-title">Recent activity</h2>
    <ul id="log" class="update-log"></ul>
  </section>
  <section class="panel" aria-labelledby="fast-title">
    <h2 id="fast-title">Live talker updates</h2>
    <p class="muted">Off by default. Normally the dashboard learns who is talking on a node each time it asks that node for its status. When this is on, each node also sends who is talking the moment it changes, over a second read-only connection that uses the same locked key. Only who is talking and who is linked is sent early; commands and settings still use the normal requests, and the dashboard goes back to them on its own if the live connection drops.</p>
    <div class="updates-row">
      <label><input id="fast-on" type="checkbox"> Follow talkers as they change</label>
      <button id="fast-save" type="button">Save</button>
    </div>
    <p class="muted" id="fast-status"></p>
  </section>
  <script src="<?= asrplus_asset('../', 'fast/fast.js') ?>"></script>
<?php endif;
asrplus_settings_page_end('updates/', 'updates.js', $ok);
