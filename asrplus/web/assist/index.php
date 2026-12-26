<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('assist/', 'ASR Assist', 'Choose what ASR Assist may do on the dashboard, and set ASR Assist on your nodes from here.', 'The ASR Assist page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="panel-title">
    <h2 id="panel-title">On the ASRPlus dashboard</h2>
    <p class="muted">ASR Assist runs the same controls as the dashboard buttons, on any node of this network. Try "connect 12345 using" and the name of a node. A node that has a control turned off still refuses it.</p>
    <div class="assist-choices">
      <label><input data-panel="on" type="checkbox"> Show ASR Assist on the dashboard</label>
      <label><input data-panel="links" type="checkbox"> Connect, disconnect and monitor</label>
      <label><input data-panel="allNodes" type="checkbox"> Commands for more than one node at once, such as "disconnect 12345 from all nodes" (off by default)</label>
      <label><input data-panel="bridges" type="checkbox"> Kick and Net Bridge, only on nodes that allow bridge controls</label>
      <label><input data-panel="bans" type="checkbox"> Ban and unban</label>
      <label><input data-panel="schedules" type="checkbox"> Schedules and timers</label>
    </div>
    <p class="muted">The microphone, read-aloud and voice are in Preferences on the dashboard. Each browser keeps its own.</p>
    <div class="updates-row"><button id="panel-save" type="button">Save</button></div>
  </section>
  <section class="panel" aria-labelledby="nodes-title">
    <h2 id="nodes-title">On the nodes</h2>
    <p class="muted">Off by default. Each node's own ASR page has its own ASR Assist. Turn this on to give the nodes you tick the same settings. Each node keeps its own settings aside and gets them back when you untick it or turn this off.</p>
    <div class="updates-row"><label><input id="nodes-on" type="checkbox"> Set ASR Assist on the nodes ticked below</label></div>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Node</th><th scope="col">ASR Assist there now</th><th scope="col">Settings</th></tr></thead>
      <tbody></tbody>
    </table></div>
    <h3>Settings for those nodes</h3>
    <div class="updates-row"><label><input id="s-enabled" type="checkbox"> Turn on ASR Assist for people signed in to those nodes</label></div>
    <div class="updates-row">
      <label>Answers from <select id="s-provider">
        <option value="quick">Quick answers (no AI, free)</option>
        <option value="local">A model on your own computer</option>
        <option value="cloud">A cloud model</option>
      </select></label>
    </div>
    <div id="model" hidden>
      <div class="updates-row">
        <label data-for="local">Address of your computer's model <input id="s-localUrl" type="url" maxlength="200" autocomplete="off" placeholder="http://192.168.1.20:11434/v1"></label>
        <label data-for="cloud">Cloud address <input id="s-cloudUrl" type="url" maxlength="200" autocomplete="off"></label>
        <label>Model name <input id="s-model" type="text" maxlength="80" autocomplete="off"></label>
      </div>
      <p class="muted" data-for="local">Every ticked node must be able to reach this address.</p>
      <p class="muted" data-for="cloud">The API key is never sent from here. Enter it once in ASR on each node, under Settings, My Account, ASR Assist settings.</p>
      <h3>What the model may see</h3>
      <p class="muted">Nothing is shared until you tick it. Passwords and keys can never be shared.</p>
      <div id="share"></div>
    </div>
    <div class="updates-row">
      <button id="nodes-save" type="button">Save and send</button>
      <button id="copy-own" type="button">Start from this node's settings</button>
    </div>
  </section>
<?php endif;
asrplus_settings_page_end('assist/', 'assist-settings.js', $ok);
