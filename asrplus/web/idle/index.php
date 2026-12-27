<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

// A page of the "Who can connect" group; it shares capacity/capacity.js and capacity/api.php
// (each save sends only this page's own settings, so one page never resets another's).
$ok = asrplus_settings_page_begin('idle/', 'Idle disconnect', 'Free up room on a busy node by disconnecting stations that have gone quiet. Off unless you turn it on.', 'Idle disconnect needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="idle-title">
    <h2 id="idle-title">When to disconnect</h2>
    <p class="muted">Off by default. When a node is nearly full, disconnect a station that has not transmitted for a while, so someone else can connect. It works only on nodes with the capacity limit. Nodes of this network, outbound links, EchoLink, private nodes, your protected stations and anyone transmitting are never disconnected. Watch only shows who would be disconnected and never acts.</p>
    <div class="updates-row">
      <label>Idle disconnect <select id="idle-mode"><option value="off">Off</option><option value="monitor">Watch only</option><option value="enforce">On</option></select></label>
    </div>
    <div class="updates-row">
      <label><input id="idle-t1-on" type="checkbox"> Tier 1</label>
      <label>at <input id="idle-t1-percent" type="number" step="1" inputmode="numeric" size="4"> % of the limit,</label>
      <label>idle <input id="idle-t1-minutes" type="number" step="1" inputmode="numeric" size="5"> minutes</label>
    </div>
    <div class="updates-row">
      <label><input id="idle-t2-on" type="checkbox"> Tier 2</label>
      <label>at <input id="idle-t2-percent" type="number" step="1" inputmode="numeric" size="4"> % of the limit,</label>
      <label>idle <input id="idle-t2-minutes" type="number" step="1" inputmode="numeric" size="5"> minutes</label>
    </div>
    <div class="updates-row">
      <label>At most one every <input id="idle-interval" type="number" step="1" inputmode="numeric" size="5"> seconds</label>
      <label>and <input id="idle-hourly" type="number" step="1" inputmode="numeric" size="3"> an hour</label>
    </div>
    <label>Never disconnect these stations (node numbers) <textarea id="idle-protected" rows="2"></textarea></label>
    <div class="updates-row"><button id="idle-save" type="button">Save idle disconnect</button></div>
    <div class="table-wrap"><table id="idle-nodes">
      <thead><tr><th scope="col">Node</th><th scope="col">Idle disconnect</th><th scope="col">Disconnected (24 h)</th></tr></thead>
      <tbody></tbody>
    </table></div>
  </section>
<?php endif;
asrplus_settings_page_end('capacity/', 'capacity.js', $ok);
