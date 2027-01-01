<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

// A node that is not a master has no network to manage; send it to the Join page.
if (asrplus_allowed() && asrplus_network()['state'] === 'missing') {
    header('Location: ../join/');
    exit;
}
$ok = asrplus_settings_page_begin('nodes/', 'Nodes', 'See every node on this network, approve new ones and remove old ones.', 'Managing nodes needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" id="list" aria-labelledby="members-title">
    <h2 id="members-title">Nodes on this network</h2>
    <div id="members" class="nodes-list" aria-live="polite"></div>
  </section>
  <section class="panel" id="join" aria-labelledby="add-title">
    <h2 id="add-title">Add a node</h2>
    <p class="muted">On the new node, open ASRPlus. A node that is not set up opens <strong>Join a network</strong> and shows a join code. Paste that code here. A code works once and lasts one hour.</p>
    <label for="join-code">Join code</label>
    <textarea id="join-code" rows="3" maxlength="4096" spellcheck="false" autocomplete="off"></textarea>
    <div class="updates-row"><button id="join-submit" type="button">Check this code</button></div>
  </section>
  <section class="panel" id="approve" aria-labelledby="approve-title">
    <h2 id="approve-title">Waiting for your approval</h2>
    <div id="pending" class="nodes-list" aria-live="polite"></div>
    <div id="approval-box" hidden>
      <h3>Approval code</h3>
      <p class="muted">Copy this to the new node now. It is shown only once and works for one hour. The new node will ask you to check that its master fingerprint is this one:</p>
      <p><code id="approval-fp"></code></p>
      <textarea id="approval-code" aria-label="Approval code" rows="3" readonly spellcheck="false"></textarea>
      <div class="updates-row"><button id="approval-copy" type="button">Copy</button> <button id="approval-hide" type="button">I copied it, hide it</button></div>
    </div>
  </section>
  <section class="panel" id="bridges" aria-labelledby="bridges-title">
    <h2 id="bridges-title">Bridges</h2>
    <p class="muted">Whether this master may control each node's bridges (link, mode, kick). It is off for every new node unless that node asked for it when it joined.</p>
    <div id="bridge-list" class="nodes-list"></div>
  </section>
  <dialog id="nodes-dialog" class="nodes-dialog" aria-labelledby="nodes-dialog-title">
    <h2 id="nodes-dialog-title"></h2>
    <p id="nodes-dialog-text"></p>
    <dl id="nodes-dialog-facts" class="nodes-facts"></dl>
    <label id="nodes-dialog-check-label" class="check" hidden><input id="nodes-dialog-check" type="checkbox"> <span id="nodes-dialog-check-text"></span></label>
    <label id="nodes-dialog-field-label" for="nodes-dialog-field" hidden></label>
    <input id="nodes-dialog-field" type="text" autocomplete="off" spellcheck="false" hidden>
    <div class="updates-row"><button id="nodes-dialog-yes" type="button"></button> <button id="nodes-dialog-no" type="button">Cancel</button></div>
  </dialog>
<?php endif;
asrplus_settings_page_end('nodes/', 'nodes.js', $ok);
