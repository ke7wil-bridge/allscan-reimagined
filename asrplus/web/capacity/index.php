<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$h = static fn(string $value): string => htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
$version = static fn(string $file): string => substr(hash_file('sha256', $file) ?: '', 0, 16);
header('Content-Type: text/html; charset=UTF-8');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');
header('X-Frame-Options: SAMEORIGIN');
header('Referrer-Policy: same-origin');
header('X-Robots-Tag: noindex, nofollow');
header("Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'");
$allowed = asrplus_allowed();
if (!$allowed) http_response_code(403);
$network = $allowed ? asrplus_network() : ['state' => 'blocked'];
$name = $network['state'] === 'ok' ? (string) $network['name'] : 'ASRPlus';
?><!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title><?= $h($name) ?> Capacity limit</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="../reports/reports.css?v=<?= $h($version(dirname(__DIR__) . '/reports/reports.css')) ?>">
  <link rel="stylesheet" href="../updates/updates.css?v=<?= $h($version(dirname(__DIR__) . '/updates/updates.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h($version(dirname(__DIR__) . '/shell.css')) ?>">
  <script src="../shell.js?v=<?= $h($version(dirname(__DIR__) . '/shell.js')) ?>"></script>
</head>
<body class="asrp-page">
<?= asrplus_page_header('capacity/', $name, 'Capacity limit', 'Cap how many stations can connect to each node. Off unless you turn it on.') ?>
<main>
<?php if (!$allowed || $network['state'] !== 'ok'): ?>
  <section class="panel" role="status">
    <h2>Sign in needed</h2>
    <p><?= $h(asrplus_signed_in() ? 'The capacity limit needs an ASR administrator account.' : 'Sign in to ASR with an administrator account, then come back to this page.') ?></p>
    <p><a href="/asr/">Open ASR</a></p>
  </section>
<?php else: ?>
  <div id="notice" role="status" aria-live="polite"></div>
  <section class="panel" aria-labelledby="limit-title">
    <h2 id="limit-title">Limit</h2>
    <div class="updates-row">
      <label>Stations per node <input id="limit" type="number" min="1" max="999" step="1" inputmode="numeric"></label>
      <label><input id="enforce" type="checkbox"> Refuse new stations when a node is full</label>
    </div>
    <p class="muted">With refusing off, nodes only count. Nodes of this network never count, and a station already connected is never dropped.</p>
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
  <section class="panel" aria-labelledby="idle-title">
    <h2 id="idle-title">Idle disconnect</h2>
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
  <section class="panel" aria-labelledby="exempt-title">
    <h2 id="exempt-title">Exemptions</h2>
    <p class="muted">The nodes of this network and its bridges never use a capacity slot and are never disconnected for being idle. Your bridges are listed here. The whitelist is off by default; while it is on, the stations on it are exempt the same way. Changes go to every node and take effect when each node receives them. A node that cannot reach the master keeps the last list it verified.</p>
    <label>Bridge nodes (node numbers, always exempt) <textarea id="exempt-bridges" rows="2"></textarea></label>
    <div class="updates-row"><label><input id="exempt-on" type="checkbox"> Use the whitelist</label></div>
    <label>Whitelisted stations (node numbers) <textarea id="exempt-list" rows="3"></textarea></label>
    <div class="updates-row"><button id="exempt-save" type="button">Save exemptions</button>
      <span id="exempt-network" class="muted"></span></div>
  </section>
  <script src="capacity.js?v=<?= $h($version(__DIR__ . '/capacity.js')) ?>"></script>
<?php endif; ?>
</main>
</body>
</html>
