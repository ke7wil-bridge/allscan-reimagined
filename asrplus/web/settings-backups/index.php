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
        <thead><tr><th scope="col">Node</th><th scope="col">Backups</th><th scope="col">Schedule (node local)</th><th scope="col">Copies kept</th><th scope="col">Settings</th><th scope="col">Off-node copy</th><th scope="col">Restore</th></tr></thead>
        <tbody></tbody>
    </table></div>
</section>
<link rel="stylesheet" href="<?= asrplus_asset('../', 'settings-backups/backups.css') ?>">
<section class="panel" aria-labelledby="destination-title">
    <h2 id="destination-title">Off-node copies (optional)</h2>
    <p>Copy this node's newest encrypted settings backup to another drive, an SFTP server, or S3-compatible storage such as Backblaze B2, Wasabi or AWS. Off by default. If a copy fails, the local backup is still kept.</p>
    <p id="destination-status" class="upload-status is-off" role="status"><span class="upload-light" aria-hidden="true"></span> <span id="destination-status-text">Loading…</span></p>
    <p><label><input id="destination-on" type="checkbox" disabled> Copy backups off this node</label></p>
    <form id="destination-form" class="destination-form" hidden>
        <p><label>Copy to
            <select id="destination-type">
                <option value="folder">A folder or USB drive on this node</option>
                <option value="sftp">An SFTP server</option>
                <option value="s3">S3-compatible storage (B2, Wasabi, AWS)</option>
            </select></label></p>
        <fieldset data-kind="folder">
            <legend>Folder or drive</legend>
            <p><label>Folder <input id="d-path" type="text" maxlength="200" placeholder="/media/usb/asrplus" autocomplete="off"></label></p>
            <p><label><input id="d-removable" type="checkbox"> This is a removable drive. Skip the copy when it is not plugged in.</label></p>
            <p>Use a folder under /media, /mnt or /srv.</p>
        </fieldset>
        <fieldset data-kind="sftp">
            <legend>SFTP server</legend>
            <p><label>Server <input id="d-host" type="text" maxlength="253" placeholder="backup.example.org" autocomplete="off"></label></p>
            <p><label>Port <input id="d-port" type="number" min="1" max="65535" value="22" inputmode="numeric"></label></p>
            <p><label>User name <input id="d-user" type="text" maxlength="32" autocomplete="off"></label></p>
            <p><label>Folder on the server <input id="d-directory" type="text" maxlength="200" placeholder="backups/asrplus" autocomplete="off"></label></p>
            <p>This node signs in with its own key, made when you save. Add this public key to the server user's authorized_keys file. The first successful test remembers the server's identity.</p>
            <p><textarea id="d-public-key" rows="2" cols="60" readonly aria-label="This node's public SFTP key">Save to create this node's key.</textarea></p>
        </fieldset>
        <fieldset data-kind="s3">
            <legend>S3-compatible storage</legend>
            <p><label>Storage address <input id="d-endpoint" type="url" maxlength="200" placeholder="https://s3.us-west-004.backblazeb2.com" autocomplete="off"></label></p>
            <p><label>Region <input id="d-region" type="text" maxlength="32" placeholder="us-west-004" autocomplete="off"></label></p>
            <p><label>Bucket <input id="d-bucket" type="text" maxlength="63" autocomplete="off"></label></p>
            <p><label>Folder in the bucket <input id="d-prefix" type="text" maxlength="200" placeholder="asrplus" autocomplete="off"></label></p>
            <p><label>Key ID <input id="d-access" type="text" maxlength="128" autocomplete="off"></label></p>
            <p><label>Secret key <input id="d-secret" type="password" maxlength="128" autocomplete="new-password"></label></p>
            <p>Use a key limited to this bucket. Saved keys are kept only on this node and are never shown again; leave them blank to keep the saved ones.</p>
        </fieldset>
        <p><button type="submit">Save</button> <button id="destination-test" type="button">Test destination</button></p>
    </form>
    <p>Copies stay encrypted with this node's backup key. Keep a copy of that key somewhere safe; without it, off-node copies cannot be read. See the Settings backups guide.</p>
</section>
<section class="panel" id="offnode-restore" aria-labelledby="offnode-title" hidden>
    <h2 id="offnode-title">Restore from an off-node copy</h2>
    <p>Use this if the copies on this node are gone. ASRPlus lists this node's copies at the destination above, fetches the one you pick, checks that this node's key opens it, then restores it the same safe way as above: a safety copy of the current settings is saved first, and everything is put back if the restore fails.</p>
    <p><strong>This node's backup key is required.</strong> The copies are encrypted with the key kept on this node and are never readable without it. If the key was lost, the off-node copies cannot be opened.</p>
    <p><button type="button" id="offnode-list">Show copies at the destination</button></p>
    <p id="offnode-notice" role="status"></p>
    <p id="offnode-pick-row" hidden><label>Copy
        <select id="offnode-pick"></select></label>
        <button type="button" id="offnode-check">Check this copy</button>
        <button type="button" id="offnode-restore-go">Restore settings from this copy</button></p>
</section>
<?php endif;
asrplus_settings_page_end('settings-backups/', 'backups.js', $ok);
