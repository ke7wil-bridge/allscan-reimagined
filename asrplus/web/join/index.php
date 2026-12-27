<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('join/', 'Join a network', 'Connect this node to an ASRPlus network that someone else runs.', 'Joining a network needs an ASR administrator account.', true);
if ($ok): ?>
  <section class="panel" aria-labelledby="join-title">
    <h2 id="join-title">Join this network</h2>
    <p class="muted" id="join-intro">Step 1: tell the master who you are. You get a join code. Give it to the network's administrator. Step 2: they send back an approval code and you finish here. Nothing changes on this node until step 2.</p>
    <div id="join-form">
      <label for="j-node">This node's number</label>
      <input id="j-node" type="text" inputmode="numeric" maxlength="10" autocomplete="off">
      <label for="j-address">This node's address, as the master reaches it</label>
      <input id="j-address" type="text" maxlength="253" autocomplete="off" spellcheck="false" placeholder="for example 192.168.1.11 or pi3.local">
      <label for="j-label">A name for this node (optional)</label>
      <input id="j-label" type="text" maxlength="48" autocomplete="off">
      <label><input id="j-bridge" type="checkbox"> Let the master control this node's bridges (off unless you tick it)</label>
      <div class="updates-row"><button id="j-start" type="button">Make my join code</button></div>
    </div>
    <div id="join-code-box" hidden>
      <h3>Your join code</h3>
      <p class="muted">Give this to the network's administrator. It works once and lasts one hour.</p>
      <textarea id="j-code" rows="3" readonly spellcheck="false"></textarea>
      <p>Fingerprint (the administrator must see this same line before approving): <code id="j-fingerprint"></code></p>
      <p id="j-bridge-note" class="muted"></p>
    </div>
  </section>
  <section class="panel" id="finish-section" aria-labelledby="finish-title" hidden>
    <h2 id="finish-title">Step 2: finish joining</h2>
    <p class="muted">Paste the approval code the administrator sent back. It must arrive within one hour.</p>
    <label for="j-approval">Approval code</label>
    <textarea id="j-approval" rows="3" maxlength="4096" spellcheck="false" autocomplete="off"></textarea>
    <div class="updates-row"><button id="j-finish" type="button">Finish joining</button></div>
  </section>
<?php endif;
asrplus_settings_page_end('join/', 'join.js', $ok);
