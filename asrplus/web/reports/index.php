<?php
declare(strict_types=1);
require __DIR__ . '/reports-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$h = static fn(string $value): string => htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
$version = static fn(string $file): string => substr(hash_file('sha256', __DIR__ . '/' . $file) ?: '', 0, 16);

if (!asrplus_allowed()) {
    http_response_code(403);
    reports_headers('text/html; charset=UTF-8');
    $message = asrplus_signed_in()
        ? 'Reports need an ASR administrator account. Ask the node owner to raise your permission.'
        : 'Sign in to ASR with an administrator account, then come back to this page.';
    ?><!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title>Reports · ASRPlus</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="reports.css?v=<?= $h($version('reports.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h(substr(hash_file('sha256', dirname(__DIR__) . '/shell.css') ?: '', 0, 16)) ?>">
  <script src="../shell.js?v=<?= $h(substr(hash_file('sha256', dirname(__DIR__) . '/shell.js') ?: '', 0, 16)) ?>"></script>
</head>
<body class="asrp-page">
<?= asrplus_page_header('reports/', 'ASRPlus', 'Reports', '', false) ?>
<main>
  <section class="panel" role="status">
    <h2>Sign in needed</h2>
    <p><?= $h($message) ?></p>
    <p><a href="/asr/">Open ASR</a></p>
  </section>
</main>
</body>
</html>
<?php
    exit;
}

$name = asrplus_display_name(reports_network_name());
reports_headers('text/html; charset=UTF-8');
?><!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title><?= $h($name) ?> Reports</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="reports.css?v=<?= $h($version('reports.css')) ?>">
  <link rel="stylesheet" href="../shell.css?v=<?= $h(substr(hash_file('sha256', dirname(__DIR__) . '/shell.css') ?: '', 0, 16)) ?>">
  <script src="../shell.js?v=<?= $h(substr(hash_file('sha256', dirname(__DIR__) . '/shell.js') ?: '', 0, 16)) ?>"></script>
</head>
<body class="asrp-page" data-network-name="<?= $h($name) ?>">
<?= asrplus_page_header('reports/', $name, 'Today so far', 'Activity, connections and talk time recorded on your network') ?>
<main>
  <div id="notice" role="status" aria-live="polite"></div>
  <section id="view-latest" class="view">
    <div id="daily-report"></div>
  </section>
  <section id="view-daily" class="view" hidden>
    <div class="panel controls">
      <label>Date <input id="daily-date" type="date"></label>
      <button id="daily-open" type="button">Open report</button>
    </div>
    <div id="report-calendar" class="report-list"></div>
  </section>
  <section id="view-analytics" class="view" hidden>
    <div class="panel controls">
      <label>From <input id="analytics-from" type="date"></label>
      <label>Through <input id="analytics-to" type="date"></label>
      <button id="analytics-load" type="button">Update graphs</button>
    </div>
    <div id="analytics-summary" class="cards"></div>
    <div class="panel chart-panel">
      <div class="chart-head">
        <h2>Network trend</h2>
        <div class="chart-controls">
          <label>Show
            <select id="analytics-resolution">
              <option value="daily">By day</option>
              <option value="hourly">By hour</option>
            </select>
          </label>
          <label>Measure
            <select id="analytics-metric">
              <option value="keyups">Key-ups</option>
              <option value="unique_connections">Connections</option>
              <option value="connected_seconds">Connected time</option>
              <option value="airtime_seconds">Talk time</option>
              <option value="peak">Most at once</option>
            </select>
          </label>
          <label>Style
            <select id="analytics-style">
              <option value="line">Line</option>
              <option value="bar">Bars</option>
            </select>
          </label>
          <button id="analytics-svg" type="button">Save SVG</button>
          <button id="analytics-png" type="button">Save PNG</button>
        </div>
      </div>
      <p id="chart-description" class="muted"></p>
      <div id="analytics-figure" role="img" aria-label="Network activity graph"><canvas id="analytics-chart" width="1200" height="460"></canvas></div>
      <div id="chart-legend" class="legend"></div>
      <p id="chart-note" class="muted chart-note"></p>
    </div>
    <div class="analytics-grid">
      <section class="panel">
        <div class="chart-head">
          <h2>Hubs compared</h2>
          <label>Measure
            <select id="hub-metric">
              <option value="keyups">Key-ups</option>
              <option value="connections">Connections</option>
              <option value="connected_seconds">Connected time</option>
              <option value="airtime_seconds">Talk time</option>
              <option value="peak">Most at once</option>
            </select>
          </label>
        </div>
        <p id="hub-description" class="muted"></p>
        <div id="hub-chart" class="bar-chart"></div>
      </section>
      <section class="panel" id="bridge-panel" hidden>
        <div class="chart-head">
          <h2>Bridges compared</h2>
          <label>Measure
            <select id="bridge-metric">
              <option value="keyups">Key-ups</option>
              <option value="airtime_seconds">Talk time</option>
              <option value="unique_stations">Most stations in a day</option>
            </select>
          </label>
        </div>
        <p id="bridge-description" class="muted"></p>
        <div id="bridge-chart" class="bar-chart"></div>
      </section>
      <section class="panel">
        <div class="chart-head">
          <h2>Most active stations</h2>
          <label>Rank by
            <select id="station-metric">
              <option value="keyups">Key-ups</option>
              <option value="airtime_seconds">Talk time</option>
              <option value="connected_seconds">Connected time</option>
            </select>
          </label>
        </div>
        <p id="ranking-description" class="muted"></p>
        <div id="ranking-chart" class="bar-chart"></div>
      </section>
      <section class="panel">
        <h2>Recording coverage</h2>
        <p id="coverage-description" class="muted"></p>
        <div id="coverage-chart" class="coverage-chart"></div>
      </section>
    </div>
  </section>
  <section id="view-station" class="view" hidden>
    <div class="panel controls">
      <label>Callsign or node <input id="station-query" maxlength="32" autocomplete="off"></label>
      <label>From <input id="station-from" type="date"></label>
      <label>Through <input id="station-to" type="date"></label>
      <button id="station-load" type="button">Search</button>
    </div>
    <div id="station-results"></div>
  </section>
  <section id="view-activity" class="view" hidden>
    <div class="panel controls">
      <label>From <input id="activity-from" type="date"></label>
      <label>Through <input id="activity-to" type="date"></label>
      <label>Account, hub or node <input id="activity-query" maxlength="40" autocomplete="off"></label>
      <button id="activity-load" type="button">Show</button>
    </div>
    <p class="muted activity-note">Every button pressed on the ASRPlus pages: who pressed it, when, where, and what happened.</p>
    <div id="activity-results"></div>
  </section>
  <section id="view-export" class="view" hidden>
    <div class="panel">
      <h2>Download reports</h2>
      <p class="muted">Tick one or more dates, then choose what to download. Files open in any spreadsheet program.</p>
      <div id="export-dates" class="date-checks"></div>
      <div class="export-actions">
        <button type="button" data-kind="summary">Daily totals (CSV)</button>
        <button type="button" data-kind="stations">Station activity (CSV)</button>
      </div>
    </div>
  </section>
</main>
<footer>Report dates follow this node's time zone (<span id="node-zone">loading</span>); clock times are shown in <span data-local-zone>your browser's time zone</span></footer>
<script src="reports.js?v=<?= $h($version('reports.js')) ?>" defer></script>
</body>
</html>
