<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

$ok = asrplus_settings_page_begin('branding/', 'Logo & name', 'Show your network\'s own logo and name at the top of every ASRPlus page. Off unless you turn it on.', 'The Logo & name page needs an ASR administrator account.');
if ($ok): ?>
  <section class="panel" aria-labelledby="branding-title" data-network-name="<?= asrplus_shell_escape((string) (asrplus_network()['name'] ?? '')) ?>">
    <h2 id="branding-title">Logo &amp; name</h2>
    <p class="muted">Off by default. While on, every ASRPlus page shows the logo and name below instead of the ASR logo and the network name. Only the pages change; nodes are never touched.</p>
    <div class="updates-row">
      <label><input id="branding-on" type="checkbox"> Use my logo and name</label>
    </div>
    <div class="updates-row">
      <label>Network name <input id="branding-name" type="text" maxlength="48" autocomplete="off" placeholder="Your network's name"></label>
      <button id="save" type="button">Save</button>
    </div>
    <p class="muted">Leave the name empty to keep the network's own name.</p>
  </section>
  <section class="panel" aria-labelledby="logo-title">
    <h2 id="logo-title">Logo</h2>
    <div class="brand-preview" aria-live="polite">
      <img id="logo-preview" src="/asr/asr-logo-bright-r-tight.png" alt="Current logo">
      <span id="logo-status" class="muted">ASR logo</span>
    </div>
    <div class="updates-row">
      <label>Pick a picture <input id="logo-file" type="file" accept="image/png,image/jpeg,image/webp"></label>
      <button id="reset-logo" type="button">Use the ASR logo</button>
    </div>
    <p class="muted">PNG, JPEG or WebP, up to 10 MB. It is shrunk to header size (at most 512 pixels tall) before it is saved, so pages stay fast. A wide logo works best, with a see-through or dark background.</p>
  </section>
<?php endif;
asrplus_settings_page_end('branding/', 'branding.js', $ok);
