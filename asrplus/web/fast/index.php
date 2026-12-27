<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('fast/', 'Live talker updates', 'See who is talking the moment it changes, on every node. Off unless you turn it on.', 'Live talker updates need an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="fast-title">
    <h2 id="fast-title">Follow talkers</h2>
    <p class="muted">Off by default. Normally the dashboard learns who is talking on a node each time it asks that node for its status. When this is on, each node also sends who is talking the moment it changes, over a second read-only connection that uses the same locked key. Only who is talking and who is linked is sent early; commands and settings still use the normal requests, and the dashboard goes back to them on its own if the live connection drops.</p>
    <div class="updates-row">
      <label><input id="fast-on" type="checkbox"> Follow talkers as they change</label>
      <button id="fast-save" type="button">Save</button>
    </div>
    <p class="muted" id="fast-status"></p>
  </section>
<?php endif;
asrplus_settings_page_end('fast/', 'fast.js', $ok);
