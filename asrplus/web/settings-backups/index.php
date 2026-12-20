<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

// Only a bounded, root-owned status projection is readable by the web user.
// No backup, key, config contents, shell command or restore action is exposed.
$ok = asrplus_settings_page_begin('settings-backups/', 'Settings backups',
    'Encrypted settings copies saved on this node.', 'An ASR administrator account is required.');
if ($ok):
    $path = '/var/lib/asrplus-settings-backup-status/status.json';
    $dir = @lstat(dirname($path));
    $file = @lstat($path);
    $status = null;
    if (is_array($dir) && ($dir['mode'] & 0170000) === 0040000 && $dir['uid'] === 0
        && ($dir['mode'] & 0022) === 0 && is_array($file)
        && ($file['mode'] & 0170000) === 0100000 && $file['uid'] === 0
        && ($file['mode'] & 0022) === 0 && $file['nlink'] === 1 && $file['size'] <= 65536) {
        $status = json_decode((string) @file_get_contents($path, false, null, 0, 65537), true);
    }
    $states = [
        'off' => 'Automatic settings backups are off.',
        'waiting' => 'Waiting for the first backup.',
        'saved' => 'Settings backup saved and verified.',
        'failed' => 'Settings backup failed. Check the local backup utility.',
    ];
    $state = is_array($status) && is_string($status['state'] ?? null) ? $status['state'] : '';
    $message = $states[$state] ?? 'No backup status reported yet. Automatic settings backups are off by default.';
    $checked = is_array($status) && is_string($status['checkedUtc'] ?? null) ? strtotime($status['checkedUtc']) : false;
    if (in_array($state, ['saved', 'waiting'], true) && ($checked === false || time() - $checked > 129600 || $checked > time() + 300)) {
        $message = 'Backup status is out of date. Check this node.';
    }
    $copies = is_array($status['copies'] ?? null) ? array_filter($status['copies'],
        static fn($name) => is_string($name) && preg_match('/^\d{8}T\d{12}Z-[a-f0-9]{8}\.asrplus$/D', $name)) : [];
?>
<section class="panel" aria-labelledby="settings-backups-title">
    <h2 id="settings-backups-title">This node</h2>
    <p role="status"><?= asrplus_shell_escape($message) ?></p>
    <?php if ($checked !== false): ?>
        <p>Last check: <?= asrplus_shell_escape(gmdate('Y-m-d H:i', $checked)) ?> UTC</p>
    <?php endif; ?>
    <p>Saved copies: <?= count($copies) ?></p>
    <p>Settings only. Nothing is restored automatically.</p>
    <p>Local administrator preview is read-only; no restore action is available.</p>
</section>
<?php endif; ?>
</main>
</body>
</html>
