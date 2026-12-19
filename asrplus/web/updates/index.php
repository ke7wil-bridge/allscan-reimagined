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
  <title><?= $h($name) ?> Updates</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="../reports/reports.css?v=<?= $h($version(dirname(__DIR__) . '/reports/reports.css')) ?>">
  <link rel="stylesheet" href="updates.css?v=<?= $h($version(__DIR__ . '/updates.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h($version(dirname(__DIR__) . '/shell.css')) ?>">
  <script src="../shell.js?v=<?= $h($version(dirname(__DIR__) . '/shell.js')) ?>"></script>
</head>
<body class="asrp-page">
<?= asrplus_page_header('updates/', $name, 'Rolling updates', 'Update ASR, and ASRPlus with it, on every node in the order you choose') ?>
<main>
<?php if (!$allowed || $network['state'] !== 'ok'): ?>
  <section class="panel" role="status">
    <h2>Sign in needed</h2>
    <p><?= $h(asrplus_signed_in() ? 'Updates need an ASR administrator account.' : 'Sign in to ASR with an administrator account, then come back to this page.') ?></p>
    <p><a href="/asr/">Open ASR</a></p>
  </section>
<?php else: ?>
  <div id="notice" role="status" aria-live="polite"></div>
  <section class="panel" aria-labelledby="switch-title">
    <h2 id="switch-title">Rolling updates</h2>
    <p id="switch-state" class="muted">Loading…</p>
    <div class="updates-row">
      <button id="switch" type="button" disabled>Turn on</button>
      <span id="release" class="muted"></span>
      <button id="check" type="button" disabled>Check for a new release</button>
    </div>
  </section>
  <section class="panel" aria-labelledby="order-title">
    <h2 id="order-title">Nodes and order</h2>
    <p class="muted">Ticked nodes are updated one at a time, top to bottom. Each must finish and settle before the next starts.</p>
    <div class="table-wrap"><table id="nodes">
      <thead><tr><th scope="col">Order</th><th scope="col">Include</th><th scope="col">Node</th><th scope="col">ASR</th><th scope="col">ASRPlus</th><th scope="col">State</th><th scope="col"><span class="visually-hidden">Move</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
    <div class="updates-row"><button id="save-order" type="button" disabled>Save order</button></div>
  </section>
  <section class="panel" aria-labelledby="window-title">
    <h2 id="window-title">When</h2>
    <div class="updates-row">
      <label><input id="anytime" type="checkbox"> Any time</label>
      <label>From <input id="window-start" type="time" value="15:00"></label>
      <label>To <input id="window-end" type="time" value="16:00"></label>
      <label>Time zone <input id="window-zone" type="text" maxlength="64" spellcheck="false"></label>
      <label>Settle each node for
        <select id="grace"><option value="60">1 minute</option><option value="120">2 minutes</option><option value="300">5 minutes</option><option value="600">10 minutes</option></select>
      </label>
      <button id="save-window" type="button" disabled>Save</button>
    </div>
    <p class="muted">A new node only starts inside the window. Traffic never holds an update: only the node's web page restarts.</p>
  </section>
  <section class="panel" aria-labelledby="run-title">
    <h2 id="run-title">Rollout</h2>
    <p id="run-state" class="muted">No rollout yet.</p>
    <ol id="run-nodes" class="run-nodes"></ol>
    <div class="updates-row">
      <button id="start" type="button" disabled>Start rollout</button>
      <button id="pause" type="button" hidden>Pause</button>
      <button id="resume" type="button" hidden>Resume</button>
      <button id="skip" type="button" hidden>Skip this node</button>
      <button id="cancel" type="button" hidden>Cancel rollout</button>
    </div>
  </section>
  <section class="panel" aria-labelledby="log-title">
    <h2 id="log-title">Recent activity</h2>
    <ul id="log" class="update-log"></ul>
  </section>
  <script src="updates.js?v=<?= $h($version(__DIR__ . '/updates.js')) ?>"></script>
<?php endif; ?>
</main>
</body>
</html>
