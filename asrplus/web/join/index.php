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
      <label class="check"><input id="j-bridge" type="checkbox"> <span>Let the master control this node's bridges (off unless you tick it)</span></label>
      <div class="updates-row"><button id="j-start" type="button">Make my join code</button></div>
    </div>
    <div id="join-code-box" hidden>
      <h3>Your join code</h3>
      <p class="muted">Give this to the network's administrator. It works once and lasts one hour.</p>
      <textarea id="j-code" aria-label="Your join code" rows="3" readonly spellcheck="false"></textarea>
      <p>Fingerprint (the administrator must see this same line before approving): <code id="j-fingerprint"></code></p>
      <p id="j-bridge-note" class="muted"></p>
    </div>
  </section>
  <section class="panel" id="finish-section" aria-labelledby="finish-title" hidden>
    <h2 id="finish-title">Step 2: finish joining</h2>
    <p class="muted">Paste the approval code the administrator sent back. It must arrive within one hour.</p>
    <label for="j-approval">Approval code</label>
    <textarea id="j-approval" rows="3" maxlength="4096" spellcheck="false" autocomplete="off"></textarea>
    <div class="updates-row"><button id="j-check" type="button">Check this code</button></div>
    <div id="j-confirm" hidden>
      <h3>Is this your master?</h3>
      <dl class="nodes-facts"><dt>Network</dt><dd id="c-network"></dd><dt>Master node</dt><dd id="c-master"></dd><dt>Master fingerprint</dt><dd id="c-fp" class="mono"></dd></dl>
      <p class="muted">Nothing has changed on this node yet. Finishing lets that master send commands here.</p>
      <label class="check"><input id="j-master-ok" type="checkbox"> <span>The master shows this same fingerprint</span></label>
      <div class="updates-row"><button id="j-finish" type="button" disabled>Finish joining</button></div>
    </div>
    <div class="updates-row"><button id="j-cancel" type="button" hidden>Start over (forget this join code)</button></div>
  </section>
  <section class="panel" id="leave-section" aria-labelledby="leave-title" hidden>
    <h2 id="leave-title">Leave this network</h2>
    <p class="muted">Use this if the master removed this node, or you want out. It turns ASRPlus off here and removes this node's network settings, keys and report history. ASR itself is not touched.</p>
    <div class="updates-row"><button id="j-leave" type="button">Leave this network</button></div>
  </section>
<?php endif;
asrplus_settings_page_end('join/', 'join.js', $ok);
