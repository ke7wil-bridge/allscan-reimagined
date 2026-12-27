<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

// A page of the "Who can connect" group; it shares capacity/capacity.js and capacity/api.php
// (each save sends only this page's own settings, so one page never resets another's).
$ok = asrplus_settings_page_begin('exempt/', 'Always allowed', 'Stations and nodes that never use a capacity slot and are never disconnected for being idle.', 'The Always allowed page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="exempt-title">
    <h2 id="exempt-title">Who is always allowed</h2>
    <p class="muted">The nodes of this network and its bridges never use a capacity slot and are never disconnected for being idle. Your bridges are listed here. The whitelist is off by default; while it is on, the stations on it do not use a capacity slot either. Each whitelist box covers one way of connecting only: a callsign under EchoLink is not exempt when the same station connects from an app. Changes are signed by this master and go to every node; a node uses them only if the signature checks out. A node that cannot reach the master, or gets a list it cannot verify, keeps the last list it verified.</p>
    <label>Bridge nodes (node numbers, always exempt) <textarea id="exempt-bridges" rows="2"></textarea></label>
    <div class="updates-row"><label><input id="exempt-on" type="checkbox"> Use the whitelist</label></div>
    <label>Whitelisted AllStar nodes (node numbers) <textarea id="exempt-list" rows="3"></textarea></label>
    <label>Whitelisted EchoLink stations (callsigns as EchoLink shows them, for example N0CALL-L) <textarea id="exempt-echolink" rows="2"></textarea></label>
    <label>Whitelisted app stations (callsigns used in the AllStar web or phone apps, or IAX account names) <textarea id="exempt-iax" rows="2"></textarea></label>
    <div class="updates-row"><button id="exempt-save" type="button">Save exemptions</button>
      <span id="exempt-network" class="muted"></span></div>
    <p id="exempt-nodes" class="muted"></p>
  </section>
<?php endif;
asrplus_settings_page_end('capacity/', 'capacity.js', $ok);
