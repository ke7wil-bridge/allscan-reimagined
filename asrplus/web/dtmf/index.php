<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('dtmf/', 'Keypad (DTMF) buttons', 'One list of custom DTMF buttons for every node. Off unless you turn it on.', 'The DTMF buttons page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="share-title">
    <h2 id="share-title">Share DTMF buttons</h2>
    <p class="muted">Off by default. ASR already lets each node keep its own Custom Cmd buttons. When sharing is on, every node of this network, this one too, shows exactly the list below instead. Each node keeps its own list aside and gets it back when you turn sharing off. While it is off, no node's buttons are touched.</p>
    <div class="updates-row">
      <label><input id="share-on" type="checkbox"> Share these buttons with every node</label>
      <button id="share-save" type="button">Save</button>
    </div>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Node</th><th scope="col">Buttons</th></tr></thead>
      <tbody></tbody>
    </table></div>
  </section>
  <section class="panel" aria-labelledby="list-title">
    <h2 id="list-title">Buttons</h2>
    <p class="muted">Up to <span id="most">24</span> buttons, in this order. A command starts with * and uses only 0-9, A-D, *, # and ;. Changes are sent when you press Save.</p>
    <div class="table-wrap"><table id="buttons">
      <thead><tr><th scope="col">Name</th><th scope="col">DTMF command</th><th scope="col"><span class="visually-hidden">Order and remove</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
    <div class="updates-row">
      <button id="add" type="button">Add a button</button>
      <button id="copy-own" type="button">Start from this node's ASR buttons</button>
    </div>
  </section>
<?php endif;
asrplus_settings_page_end('dtmf/', 'dtmf.js', $ok);
