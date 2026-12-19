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
  <title><?= $h($name) ?> Bans</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="../reports/reports.css?v=<?= $h($version(dirname(__DIR__) . '/reports/reports.css')) ?>">
  <link rel="stylesheet" href="../updates/updates.css?v=<?= $h($version(dirname(__DIR__) . '/updates/updates.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h($version(dirname(__DIR__) . '/shell.css')) ?>">
  <script src="../shell.js?v=<?= $h($version(dirname(__DIR__) . '/shell.js')) ?>"></script>
</head>
<body class="asrp-page">
<?= asrplus_page_header('bans/', $name, 'Bans', 'Share bans across the whole network. Off unless you turn it on.') ?>
<main>
<?php if (!$allowed || $network['state'] !== 'ok'): ?>
  <section class="panel" role="status">
    <h2>Sign in needed</h2>
    <p><?= $h(asrplus_signed_in() ? 'The Bans page needs an ASR administrator account.' : 'Sign in to ASR with an administrator account, then come back to this page.') ?></p>
    <p><a href="/asr/">Open ASR</a></p>
  </section>
<?php else: ?>
  <div id="notice" role="status" aria-live="polite"></div>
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
  <script src="bans.js?v=<?= $h($version(__DIR__ . '/bans.js')) ?>"></script>
<?php endif; ?>
</main>
</body>
</html>
