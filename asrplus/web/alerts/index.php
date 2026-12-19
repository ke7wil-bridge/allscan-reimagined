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
  <title><?= $h($name) ?> Alerts</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="../reports/reports.css?v=<?= $h($version(dirname(__DIR__) . '/reports/reports.css')) ?>">
  <link rel="stylesheet" href="../updates/updates.css?v=<?= $h($version(dirname(__DIR__) . '/updates/updates.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h($version(dirname(__DIR__) . '/shell.css')) ?>">
  <script src="../shell.js?v=<?= $h($version(dirname(__DIR__) . '/shell.js')) ?>"></script>
</head>
<body class="asrp-page">
<?= asrplus_page_header('alerts/', $name, 'Alerts', 'Get a message when a node stops reporting, fills up or drops a station. Off unless you turn it on.') ?>
<main>
<?php if (!$allowed || $network['state'] !== 'ok'): ?>
  <section class="panel" role="status">
    <h2>Sign in needed</h2>
    <p><?= $h(asrplus_signed_in() ? 'The Alerts page needs an ASR administrator account.' : 'Sign in to ASR with an administrator account, then come back to this page.') ?></p>
    <p><a href="/asr/">Open ASR</a></p>
  </section>
<?php else: ?>
  <div id="notice" role="status" aria-live="polite"></div>
  <section class="panel" aria-labelledby="alerts-title">
    <h2 id="alerts-title">Alerts</h2>
    <p class="muted">Off by default. While on, this node checks the network every minute and sends one short message when a problem starts, and another when it clears. It only reads what this node already knows; it never changes a node.</p>
    <div class="updates-row">
      <label><input id="alerts-on" type="checkbox"> Send alerts</label>
    </div>
    <h3>Right now</h3>
    <ul id="active"></ul>
  </section>
  <section class="panel" aria-labelledby="when-title">
    <h2 id="when-title">When to alert</h2>
    <div id="events" class="updates-row"></div>
    <div class="updates-row">
      <label>Not reporting for <input id="downMinutes" type="number" inputmode="numeric" size="4"> minutes</label>
      <label>Status feed older than <input id="staleMinutes" type="number" inputmode="numeric" size="4"> minutes</label>
      <label>Capacity at <input id="capacityPercent" type="number" inputmode="numeric" size="4"> % of the limit</label>
      <label>Remind every <input id="reminderHours" type="number" inputmode="numeric" size="4"> hours (0 = never)</label>
    </div>
    <div class="updates-row">
      <label><input id="quiet-on" type="checkbox"> Quiet hours</label>
      <label>from <input id="quiet-start" type="time"></label>
      <label>to <input id="quiet-end" type="time"></label>
    </div>
    <p class="muted">During quiet hours nothing is sent. A problem still there when they end is sent then.</p>
    <div class="updates-row"><button id="save" type="button">Save</button></div>
  </section>
  <section class="panel" aria-labelledby="channels-title">
    <h2 id="channels-title">Where to send</h2>
    <div class="table-wrap"><table id="channels">
      <thead><tr><th scope="col">Name</th><th scope="col">Type</th><th scope="col">On</th><th scope="col">Last send</th><th scope="col"><span class="visually-hidden">Actions</span></th></tr></thead>
      <tbody></tbody>
    </table></div>
    <div class="updates-row"><button id="add" type="button">Add a channel</button><button id="test-all" type="button">Send a test to all</button></div>
    <form id="editor" hidden>
      <h3 id="editor-title">Channel</h3>
      <div class="updates-row">
        <label>Type <select id="c-type"></select></label>
        <label>Name <input id="c-name" type="text" maxlength="40"></label>
        <label><input id="c-on" type="checkbox" checked> On</label>
      </div>
      <div class="updates-row" data-for="email">
        <label>Send to <input id="c-to" type="text" maxlength="400" autocomplete="off" placeholder="you@example.com"></label>
        <label>From <input id="c-from" type="email" maxlength="254" autocomplete="off"></label>
        <label>Mail relay <input id="c-host" type="text" maxlength="253" autocomplete="off" placeholder="localhost"></label>
        <label>Port <input id="c-port" type="number" inputmode="numeric" size="5" value="587"></label>
        <label>Security <select id="c-security"><option value="starttls">STARTTLS</option><option value="ssl">SSL/TLS</option></select></label>
        <label>User <input id="c-user" type="text" maxlength="254" autocomplete="off"></label>
        <label>Password <input id="c-password" type="password" maxlength="500" autocomplete="new-password"></label>
      </div>
      <div class="updates-row" data-for="ntfy">
        <label>Server <input id="c-server" type="url" maxlength="500" placeholder="https://ntfy.sh"></label>
        <label>Topic <input id="c-topic" type="text" maxlength="64" autocomplete="off"></label>
        <label>Access token (optional) <input id="c-ntoken" type="password" maxlength="500" autocomplete="new-password"></label>
      </div>
      <div class="updates-row" data-for="telegram">
        <label>Bot token <input id="c-ttoken" type="password" maxlength="500" autocomplete="new-password"></label>
        <label>Chat id <input id="c-chat" type="text" maxlength="40" autocomplete="off"></label>
      </div>
      <div class="updates-row" data-for="discord slack">
        <label>Webhook address <input id="c-url" type="password" maxlength="500" autocomplete="new-password"></label>
      </div>
      <p class="muted" id="c-secret-note">Passwords, tokens and webhook addresses are kept on this node only and are never shown again. Leave one blank to keep the saved one.</p>
      <div class="updates-row"><button id="c-save" type="submit">Save channel</button><button id="c-cancel" type="button">Cancel</button></div>
    </form>
  </section>
  <section class="panel" aria-labelledby="reports-title">
    <h2 id="reports-title">Report email</h2>
    <p class="muted">Off by default. While on, this node emails the network report to your email channels: the daily one after each day ends, and a weekly summary if you choose. Reports from before you turn it on are never sent.</p>
    <div class="updates-row">
      <label><input id="r-on" type="checkbox"> Email reports</label>
      <label><input id="r-daily" type="checkbox"> Daily report</label>
      <label><input id="r-weekly" type="checkbox"> Weekly summary</label>
    </div>
    <div class="updates-row">
      <label>Send at <input id="r-time" type="time"></label>
      <label>Weekly on <select id="r-weekday"><option value="0">Monday</option><option value="1">Tuesday</option><option value="2">Wednesday</option><option value="3">Thursday</option><option value="4">Friday</option><option value="5">Saturday</option><option value="6">Sunday</option></select></label>
      <label>Busiest stations to list <input id="r-top" type="number" inputmode="numeric" min="0" max="25" size="4"></label>
    </div>
    <fieldset class="updates-row"><legend>Send to</legend><div id="r-channels"></div></fieldset>
    <p class="muted" id="r-status"></p>
    <div class="updates-row"><button id="r-save" type="button">Save</button><button id="r-test" type="button">Send a test report</button></div>
  </section>
  <section class="panel" aria-labelledby="history-title">
    <h2 id="history-title">Recent messages</h2>
    <div class="table-wrap"><table id="history">
      <thead><tr><th scope="col">When</th><th scope="col">Message</th><th scope="col">Sent to</th><th scope="col">Failed</th></tr></thead>
      <tbody></tbody>
    </table></div>
  </section>
  <script src="alerts.js?v=<?= $h($version(__DIR__ . '/alerts.js')) ?>"></script>
<?php endif; ?>
</main>
</body>
</html>
