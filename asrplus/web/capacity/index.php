<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';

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
</head>
<body>
<header class="topbar">
  <div>
    <div class="eyebrow"><a href="../">&larr; Back to dashboard</a></div>
    <h1><?= $h($name) ?> Capacity limit</h1>
    <p>Cap how many stations can connect to each node. Off unless you turn it on.</p>
  </div>
</header>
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
  <script src="capacity.js?v=<?= $h($version(__DIR__ . '/capacity.js')) ?>"></script>
<?php endif; ?>
</main>
</body>
</html>
