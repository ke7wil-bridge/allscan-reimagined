<?php
declare(strict_types=1);
require __DIR__ . '/asrplus-common.php';
header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');
header('Cache-Control: no-store');

$notice = '';
$network = ['state' => 'blocked'];
if (!asrplus_signed_in()) {
    http_response_code(403);
    $notice = 'Sign in to ASR with an administrator account, then come back to this page.';
} elseif (!asrplus_allowed()) {
    http_response_code(403);
    $notice = 'ASRPlus needs an ASR administrator account. Ask the node owner to raise your permission.';
} else {
    $network = asrplus_network();
    if ($network['state'] !== 'ok') $notice = asrplus_setup_message($network['state']);
}
$title = $network['state'] === 'ok' ? $network['name'] : 'ASRPlus';
$h = static fn(string $value): string => htmlspecialchars($value, ENT_QUOTES, 'UTF-8');
?><!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title><?= $h($title) ?> · ASRPlus</title>
  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">
  <link rel="stylesheet" href="asrplus.css?v=<?= $h(substr(hash_file('sha256', __DIR__ . '/asrplus.css') ?: '', 0, 16)) ?>">
</head>
<?php if ($notice !== ''): ?>
<body class="asrplus-notice-page">
  <header class="topbar">
    <div class="brand"><img src="/asr/asr-logo-bright-r-tight.png" alt="ASR"><div class="brand-copy"><h1><span class="brand-title-line">ASRPlus</span> <span class="brand-title-line brand-title-secondary">Network Monitor</span></h1><div class="brand-subtitle">Your own network of ASR nodes</div></div></div>
  </header>
  <main id="modules">
    <section class="dashboard-section asrplus-notice" role="status">
      <h2 class="section-heading"><?= $network['state'] === 'blocked' ? 'Sign in needed' : 'ASRPlus is not ready' ?></h2>
      <p><?= $h($notice) ?></p>
      <p><a href="/asr/">Open ASR</a></p>
    </section>
  </main>
</body>
</html>
<?php exit; endif; ?>
<body data-command-modify="1">
  <header class="topbar">
    <div class="brand"><img src="/asr/asr-logo-bright-r-tight.png" alt="ASR"><div class="brand-copy"><h1><span class="brand-title-line"><?= $h($network['name']) ?></span> <span class="brand-title-line brand-title-secondary">Monitor</span></h1><div class="brand-subtitle">Real-Time Hub Status, Connections, Activity &amp; Controls</div><div class="brand-status" id="summary">Loading hub status…</div></div></div>
    <nav class="system-access menu-wrap" aria-label="Menu"><button id="menu-toggle" class="menu-toggle" type="button" aria-label="Menu" aria-expanded="false" aria-controls="menu-panel"><span class="menu-icon" aria-hidden="true">☰</span> <span class="menu-label">Menu</span></button><div id="menu-panel" class="menu-panel" hidden><label class="theme-control"><span>Theme</span><select id="theme" aria-label="Theme"><option value="standard">Standard</option><option value="dark">Dark Side</option><option value="light">Bright Side</option><option value="ocean">Deep Ocean</option><option value="matrix">Matrix</option></select></label><a id="reports-link" href="reports/">Reports</a><a id="updates-link" href="updates/">Updates</a><a id="capacity-link" href="capacity/">Capacity limit</a><a id="bans-link" href="bans/">Bans</a><a id="alerts-link" href="alerts/">Alerts</a><button id="preferences-menu" type="button" aria-haspopup="dialog">Preferences</button><a id="asr-link" href="/asr/">Open ASR</a></div></nav>
  </header>
  <dialog id="appearance-settings-dialog" class="ban-dialog" aria-labelledby="appearance-settings-title">
    <h2 id="appearance-settings-title">Preferences</h2>
    <fieldset><legend>Display</legend><label class="appearance-checkbox"><input id="sticky-header-toggle" type="checkbox" checked> Enable Sticky Header</label>
      <p>Keep the dashboard header visible while scrolling. Saved in this browser.</p></fieldset>
    <form method="dialog"><button type="submit">Done</button></form>
  </dialog>
  <dialog id="network-map-dialog" class="network-map-dialog" aria-label="AllStarLink bubble network map">
    <div class="network-map-toolbar"><strong id="network-map-title">Network map</strong><div class="network-map-actions"><button type="button" id="network-map-zoom-out" aria-label="Zoom out">−</button><button type="button" id="network-map-zoom-in" aria-label="Zoom in">+</button><button type="button" id="network-map-fill">Fill</button><button type="button" id="network-map-close">Close</button></div></div>
    <div class="network-map-help" aria-label="Network map instructions"><b>Click</b> for details <span aria-hidden="true">·</span> <b>Double-click</b> to expand/collapse <span aria-hidden="true">·</span> <b>Drag</b> to move stations</div>
    <aside id="network-node-info" class="network-node-info" hidden aria-live="polite"></aside><div class="network-map-viewport"><svg id="network-map-graph" role="img" aria-label="Network connections" viewBox="0 0 1000 700" hidden></svg><img id="network-map-image" alt="AllStarLink bubble network map" hidden><span id="network-map-loading" role="status">Loading map…</span></div>
  </dialog>
  <main id="modules">
    <p id="error" role="status"></p>
    <section id="command-center" aria-label="Command Center">
      <form id="network-command-form" class="network-command-layout">
        <div class="network-command-entry">
          <select id="command-hub" aria-label="Command hub" disabled><option value="">Hub</option></select>
          <input id="command-node" aria-label="Node number" placeholder="Node #" inputmode="numeric" maxlength="10" pattern="[0-9]{3,10}" required disabled>
          <select id="command-action" aria-label="Connection action" disabled>
            <option value="connect">Connect</option>
            <option value="disconnect">Disconnect</option>
          </select>
          <button id="command-go" type="submit" disabled>Go</button>
          <label class="command-perm-label"><input id="command-perm" type="checkbox" disabled> Perm</label>
        </div>
        <details id="command-messages" class="network-command-messages">
          <summary><strong>Node Messages</strong><span id="command-message-preview" aria-live="polite">Select a hub</span></summary>
          <div id="command-message-history" role="log" aria-label="Selected hub command responses"></div>
        </details>
      </form>
    </section>
    <section id="talkers" class="dashboard-section movable-module" data-module="talkers" aria-label="Current and recent talkers"><h2 class="section-heading"><button class="module-handle" type="button" title="Drag to move" aria-label="Move Talkers">⋮⋮</button>Talkers</h2><div id="talker-cards" class="talker-cards"></div></section>
    <section id="connections" class="movable-module" data-module="connections" aria-label="All hub connections">
      <button class="module-handle connection-module-handle" type="button" title="Drag all hub connections" aria-label="Move all hub connections">⋮⋮</button>
      <div id="hubs" aria-live="polite"></div>
    </section>
  </main>
  <footer><span id="updated">Waiting for connections…</span><span class="footer-brand"><img src="/asr/asr-logo-bright-r-tight.png" alt="ASR">ASRPlus</span></footer>
  <script src="asrplus.js?v=<?= $h(substr(hash_file('sha256', __DIR__ . '/asrplus.js') ?: '', 0, 16)) ?>" defer></script>
</body>
</html>
