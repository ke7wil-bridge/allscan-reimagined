<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('capacity/', 'Station limit', 'Cap how many stations can connect to each node. Off unless you turn it on.', 'The Station limit page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="limit-title">
    <h2 id="limit-title">Limit</h2>
    <div class="updates-row">
      <label>Stations per node <input id="limit" type="number" min="1" max="999" step="1" inputmode="numeric"></label>
      <label><input id="enforce" type="checkbox"> Refuse new stations when a node is full</label>
    </div>
    <p class="muted">With refusing off, nodes only count. Nodes of this network never count, and a station already connected is never dropped.</p>
    <p class="muted">A node that runs AllStarLink in Docker needs one restart before the limit starts, and one more if you turn the limit off. When it says “Press Restart now”, press the button on that node's row: calls on that node drop for about 1 minute, and the limit starts as soon as the node is back. You are asked before anything restarts.</p>
  </section>
  <section class="panel" aria-labelledby="nodes-title">
    <h2 id="nodes-title">Nodes</h2>
    <p class="muted">Ticked nodes get the capacity limit. It starts working after that node's Asterisk restarts, which happens only when you press Restart.</p>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Include</th><th scope="col">Node</th><th scope="col">In use</th><th scope="col">Refused (24 h)</th><th scope="col">State</th><th scope="col"><span class="visually-hidden">Restart</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
    <div class="updates-row"><button id="save" type="button" disabled>Save</button></div>
  </section>
  <section class="panel" aria-labelledby="rec-title">
    <h2 id="rec-title">Message for refused stations</h2>
    <p class="muted">Off by default: a refused station is simply disconnected. Turn it on to play one short message (up to <span id="rec-max">15</span> seconds) once, then disconnect. Every node plays the same recording. It only plays on nodes that refuse when full.</p>
    <div class="updates-row">
      <label><input id="rec-on" type="checkbox"> Play a message to refused stations</label>
    </div>
    <div id="rec-body" hidden>
      <div class="updates-row">
        <label><input type="radio" name="rec-kind" value="text" checked> Type a message</label>
        <label><input type="radio" name="rec-kind" value="upload"> Upload a recording</label>
      </div>
      <div id="rec-text-box">
        <label>Message <textarea id="rec-text" rows="3" maxlength="400"></textarea></label>
        <div class="updates-row">
          <label>Voice <select id="rec-voice"></select></label>
        </div>
      </div>
      <div id="rec-upload-box" hidden>
        <label>Audio file (WAV, MP3, OGG or FLAC, up to 3 MB) <input id="rec-file" type="file" accept=".wav,.mp3,.ogg,.flac,audio/*"></label>
      </div>
      <div class="updates-row">
        <button id="rec-save" type="button">Make recording</button>
        <button id="rec-play" type="button" disabled>Play what callers hear</button>
        <span id="rec-status" class="muted" role="status"></span>
      </div>
    </div>
  </section>
<?php endif;
asrplus_settings_page_end('capacity/', 'capacity.js', $ok);
