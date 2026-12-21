<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('favorites/', 'Shared Favorites', 'Keep the general ASR Favorites list shared across hubs.', 'Shared Favorites needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="share-title">
    <h2 id="share-title">Share Favorites</h2>
    <p>Off by default. The master keeps the shared list. If a hub has its own changes, choose which list to keep or merge them. Nodes keep their current Favorites if sharing is turned off.</p>
    <div class="updates-row">
      <label><input id="share-on" type="checkbox" disabled> Share Favorites with every hub</label>
      <button id="refresh" type="button">Refresh</button>
    </div>
  </section>
  <section class="panel" aria-labelledby="hubs-title">
    <h2 id="hubs-title">Hubs</h2>
    <div id="hubs" aria-live="polite"></div>
  </section>
<?php endif;
asrplus_settings_page_end('favorites/', 'favorites.js', $ok);
