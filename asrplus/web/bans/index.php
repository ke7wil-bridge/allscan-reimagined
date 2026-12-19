<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('bans/', 'Bans', 'Share bans across the whole network. Off unless you turn it on.', 'The Bans page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="share-title">
    <h2 id="share-title">Share bans</h2>
    <p class="muted">Off by default. ASR keeps the ban lists on this node and always applies a ban here. When sharing is on, each new ban or unban made here is also sent to every other node of this network that allows bans. While it is off, nothing is sent and the other nodes refuse network bans. Bans already made stay where they are.</p>
    <div class="updates-row">
      <label><input id="share-on" type="checkbox"> Share bans with every node</label>
      <button id="share-save" type="button">Save</button>
    </div>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Node</th><th scope="col">Bans</th></tr></thead>
      <tbody></tbody>
    </table></div>
  </section>
  <section class="panel" id="ban-panel" aria-labelledby="ban-title" hidden>
    <h2 id="ban-title">Ban a station</h2>
    <p class="muted">A callsign ban keeps that person off AllStar, EchoLink and your bridges. A node ban blocks one AllStar node. Nodes of this network cannot be banned.</p>
    <div class="updates-row">
      <label>Type <select id="ban-kind"><option value="callsign">Callsign</option><option value="node">Node number</option></select></label>
      <label>Who <input id="ban-value" type="text" maxlength="12" autocomplete="off" size="12"></label>
      <label>For <select id="ban-duration"></select></label>
    </div>
    <label>Reason (optional, node bans only) <input id="ban-reason" type="text" maxlength="160"></label>
    <div class="updates-row"><button id="ban-go" type="button">Ban</button></div>
  </section>
  <section class="panel" id="list-panel" aria-labelledby="list-title" hidden>
    <h2 id="list-title">Current bans</h2>
    <p id="list-problem" class="muted"></p>
    <div class="table-wrap"><table id="bans">
      <thead><tr><th scope="col">Who</th><th scope="col">Type</th><th scope="col">Ends</th><th scope="col">Reason</th><th scope="col"><span class="visually-hidden">Remove</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
  </section>
<?php endif;
asrplus_settings_page_end('bans/', 'bans.js', $ok);
