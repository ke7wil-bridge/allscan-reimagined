<?php
declare(strict_types=1);
require dirname(__DIR__) . '/asrplus-common.php';
require dirname(__DIR__) . '/asrplus-shell.php';

// Only a bounded, root-owned status projection is readable by the web user.
// No backup, key or config contents are exposed; restore goes through the admin-only helper.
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
        <p>Last check: <?= asrplus_shell_escape(is_string($status['checkedLocal'] ?? null) ? $status['checkedLocal'] : 'Local time not yet reported') ?></p>
    <?php endif; ?>
    <?php if (is_string($status['latestLocal'] ?? null) && $status['latestLocal'] !== ''): ?>
        <p>Last verified: <?= asrplus_shell_escape($status['latestLocal']) ?></p>
    <?php endif; ?>
    <p>Saved copies: <?= count($copies) ?></p>
    <p>Settings only. Nothing is restored automatically.</p>
    <?php
    $verify = is_array($status['verify'] ?? null) ? $status['verify'] : null;
    $vok = is_array($verify) ? ($verify['result'] ?? '') : '';
    if ($state !== 'off' && $state !== ''):
        $light = $vok === 'ok' ? 'good' : ($vok === 'failed' ? 'bad' : 'unknown');
        $vtext = $vok === 'ok' ? 'Newest backup checked and readable.' : ($vok === 'failed' ? 'Newest backup could not be read. Run a check.' : 'Newest backup not checked yet.');
    ?>
    <p id="backup-verify-light" class="verify-light verify-light-<?= $light ?>" role="status">
        <span aria-hidden="true"><?= $light === 'good' ? '●' : ($light === 'bad' ? '●' : '○') ?></span>
        <?= asrplus_shell_escape($vtext) ?>
        <?php if (is_array($verify) && is_string($verify['atLocal'] ?? null) && $verify['atLocal'] !== ''): ?>(<?= asrplus_shell_escape($verify['atLocal']) ?>)<?php endif; ?>
    </p>
    <?php endif; ?>
</section>
<section class="panel" aria-labelledby="backup-control-title">
    <h2 id="backup-control-title">Automatic backups</h2>
    <p>On the network master, turn backups on or off for each node. Each node uses its own local time and keeps its own encrypted copies.</p>
    <p id="backup-notice" role="status"></p>
    <p><button type="button" id="backup-verify">Check newest backup now</button>
    Opens the newest copy to make sure it can be read. Nothing is changed.</p>
    <p>Restore is available only for nodes with automatic backups turned on.</p>
    <div class="table-wrap"><table id="backup-nodes">
        <thead><tr><th scope="col">Node</th><th scope="col">Backups</th><th scope="col">Schedule (node local)</th><th scope="col">Copies kept</th><th scope="col">Settings</th><th scope="col">Restore</th></tr></thead>
        <tbody></tbody>
    </table></div>
</section>
<?php endif;
asrplus_settings_page_end('settings-backups/', 'backups.js', $ok);
