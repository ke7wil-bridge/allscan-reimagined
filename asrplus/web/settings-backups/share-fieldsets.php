<?php
// Shared by the settings-copy and full-backup forms so the two stay identical.
function asrplus_share_fieldsets(string $p, string $what, string $folder): void
{
    $p = htmlspecialchars($p, ENT_QUOTES);
    $what = htmlspecialchars($what, ENT_QUOTES);
    $folder = htmlspecialchars($folder, ENT_QUOTES);
?>
        <fieldset data-kind="smb">
            <legend>Windows / Samba share (SMB)</legend>
            <p><label>Server <input id="<?= $p ?>-shost" type="text" maxlength="253" placeholder="nas.local or 192.168.1.20" autocomplete="off"></label></p>
            <p><label>Share name <input id="<?= $p ?>-sshare" type="text" maxlength="80" placeholder="backups" autocomplete="off"></label></p>
            <p><label>Folder on the share (optional) <input id="<?= $p ?>-spath" type="text" maxlength="200" placeholder="<?= $folder ?>" autocomplete="off"></label></p>
            <p><label>User name (empty for a guest share) <input id="<?= $p ?>-suser" type="text" maxlength="64" autocomplete="off"></label></p>
            <p><label>Password <input id="<?= $p ?>-spass" type="password" maxlength="128" autocomplete="new-password"></label></p>
            <p><label>Domain or workgroup (optional) <input id="<?= $p ?>-sdomain" type="text" maxlength="64" autocomplete="off"></label></p>
            <p><label>Windows share version
                <select id="<?= $p ?>-sver"><option value="3.0">3.0 (most servers)</option><option value="3.1.1">3.1.1 (newest)</option><option value="2.1">2.1 (older NAS)</option></select></label></p>
            <p>The share is connected only while a <?= $what ?> is sent, then disconnected. The saved password stays on this node and is never shown again; leave it blank to keep it. This needs the cifs-utils package, which ASRPlus never installs for you.</p>
        </fieldset>
        <fieldset data-kind="nfs">
            <legend>NFS share</legend>
            <p><label>Server <input id="<?= $p ?>-nhost" type="text" maxlength="253" placeholder="nas.local or 192.168.1.20" autocomplete="off"></label></p>
            <p><label>Exported folder <input id="<?= $p ?>-nexport" type="text" maxlength="200" placeholder="/volume1/backups" autocomplete="off"></label></p>
            <p><label>Folder inside it (optional) <input id="<?= $p ?>-npath" type="text" maxlength="200" placeholder="<?= $folder ?>" autocomplete="off"></label></p>
            <p>The share is connected only while a <?= $what ?> is sent, then disconnected. The server must allow this node's address. This needs the nfs-common package, which ASRPlus never installs for you.</p>
        </fieldset>
<?php
}
?>
