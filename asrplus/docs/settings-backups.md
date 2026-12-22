# Node settings backups — draft integration slice

This is a local node engine, not a full disk backup. It is disabled by default.
The master distributes signed per-node `settingsBackup`, `settingsBackupHour`
and `settingsBackupRetention` policy values. The default is off, 03:00 in each node’s local timezone, and seven copies. Retention is 1–30 copies. The installed
timer offers four bounded windows at :00, :15, :30 and :45 in the selected
hour; a verified copy prevents another copy in that node-local date. During
a spring-forward gap the corresponding hour after the jump is used; a fall-back
repeated hour does not create a second copy. Archives and internal timestamps
use UTC; the page and card display node-local times with zone abbreviations.

## Scope and encryption

Captures regular /etc/asterisk/*.conf and /etc/asterisk/custom/*.conf,
ASR config.json, secrets.json and station-map-cache.json, and explicitly listed
ASRPlus settings files (network, agent, policy, alerts, update configuration
and role). No signing keys, SSH keys, enrollment material, arbitrary includes
outside those paths, audio, recordings, databases, logs or full disks.
Non-regular files and symlinks are rejected rather than dereferenced.
ASRPlus settings may contain credentials: all captured bytes are encrypted
in memory with ASR's existing authenticated backup encryption (AES-GCM with
scrypt). The encrypted ASRPlus payload is a distinct versioned settings
bundle, not a browser-importable ASR archive. No plaintext archive is written.
The random node-local encryption key is kept in the root-only backup
directory; it is never included in archives or status. Loss of the key means
loss of access to these local copies. This is not off-node disaster recovery.

New archives are authenticated and checked before publication and pruning.
The previous copies are not pruned on capture/encryption/verification failure.
Only files matching the engine's own backup naming convention are eligible.
A missing key with existing copies is an error, never a silent key reset.
The archive is bound to the machine ID. The preview compares file content
without exposing any values, never writes source files, and does not apply anything. Files present only on the target would be left alone.

The package installer and upgrader install the timer and root-owned status
directory. ASRPlus setup enables the timer, but the engine remains inert until
the signed policy turns it on. Members report only bounded metadata (state,
schedule, retention, count, check time and latest verified time); archive names,
keys and contents never leave the node. The master records that projection in
the existing per-member status record and shows a read-only light on each node
card. The linked `/asr/asrplus/settings-backups/` page shows this node's local
status. On the master open Settings backups and click the checkbox for a node
(including the master itself) to enable or disable it. Members receive signed
settings on their next contact; the master applies its own setting locally.

## Test-restore check and Restore settings (optional)

Both are available only while a node's automatic backups are on. Nothing runs
and nothing is shown while backups are off.

Check: after each scheduled run (and on the page's "Check newest backup now"
button, on the master) the node decrypts and validates its newest copy without
applying it. The result and node-local time are kept beside the status file
(`verify.json`, folded into `status.json`) and shown as a light on the Settings
backups page; the node card tooltip also reports it. A failed check never
changes or prunes anything.

Restore: on the master's Settings backups page, "Restore settings" on a node's
row asks for one plain-language confirmation. On the master you may pick any
retained copy; for a member the master sends a signed one-shot
`settingsRestoreRequest` and the member restores its newest copy the next time
it contacts the master (once per new request value). Before anything is
written the node saves an encrypted safety copy of its current settings
(`prerestore-*.asrplus`, last three kept, never counted among scheduled copies
or pruned with them). Files are replaced one at a time keeping owner and mode;
symlinks and unexpected file types are refused. If any step fails, every file
already changed is put back and the result says so (`restore.json`: ok,
rolledback or failed). Files present only on the node are left alone. Services
such as Asterisk pick up restored files when they next reload; the restore does
not restart them. Only the admin-only web helper (root, one sudo rule) and the
signed member policy can start a restore.

Local diagnostic commands, on an approved test node only:
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py enable --keep 7
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py status
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py preview <listed-name>
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py verify
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py restore [<listed-name>]
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py disable

## Off-node copies (optional, off by default)

Each node can copy its newest encrypted settings archive to one destination.
Set it on that node's own Settings backups page (master or member), in the
"Off-node copies" section; the form stays hidden until the box is ticked.
Administrator accounts only; the root helper re-checks every field.

- **Folder or USB drive:** a folder under /media, /mnt or /srv. Tick
  "removable drive" to skip the copy when the drive is not mounted, so nothing
  lands on the node's own disk. Symlinked folders are refused.
- **SFTP server:** the node makes its own ed25519 key on save and shows only
  the public key; add it to the server user's authorized_keys. "Test
  destination" pins the server's identity; scheduled copies then require that
  identity (a changed server key fails until tested again). Uses the OpenSSH
  `sftp` client already on ASL3 nodes.
- **S3-compatible (B2, Wasabi, AWS and others):** https storage address,
  region, bucket, folder, key ID and secret key. Requests are signed in Python
  (AWS Signature V4, path-style addressing); no extra packages.

Copies go to `<folder>/<node host name>/<archive name>` and are never
overwritten or deleted by ASRPlus; prune them at the destination.

**Credentials.** Stored in `/var/lib/asrplus-settings-backup/destination.json`
(root, 0600, inside the 0700 backup directory). They are never returned to the
page (only "saved" and the last four characters of the key ID), never put on a
command line, never logged, and never in the status file, member reports or
the master's status feed. Leave key fields blank to keep the saved ones.

**Schedule and retries.** `asrplus-settings-backup-upload.service` runs after
each successful backup check (every 15 minutes, via `OnSuccess=`) in its own
sandbox with network access; the local backup unit stays network-free. It
copies each new archive once. Each run tries twice; after six failed runs the
copy is marked failed until the next local archive. A failed copy never
changes, prunes or blocks local backups and exits 0.

**Status.** `/var/lib/asrplus-settings-backup-status/destination.json` holds
state (off, waiting, uploaded, failed), destination type and node-local
times. Members report the same bounded projection; the master's Automatic
backups table shows an "Off-node copy" light per node.

**Encryption key.** Copies stay encrypted with the node's own key in
`/var/lib/asrplus-settings-backup/encryption.key`, which is never copied off
the node. Keep a copy of it somewhere safe (as root, at the console); without
it, off-node copies cannot be read.

Full-disk (restic) backups, rclone remotes and VM qualification are not implemented in this slice.

## Restore from an off-node copy (optional, needs off-node copies on)

When off-node copies are on, the page shows "Restore from an off-node copy".
Administrator accounts only, per node, on that node's own page; the root
helper re-checks every field. Use it when the copies on the node are gone.

1. "Show copies at the destination" lists this node's archives (newest first,
   at most 30, node-local times) from the saved folder/USB, SFTP or S3
   destination, using the same root-only credentials and pinned SFTP identity
   as the copy job. Only names in the engine's own naming form are listed;
   links, folders, empty and oversize (over 20 MB) files are ignored.
2. "Check this copy" fetches it into a private staging folder
   (`offnode-staging`, 0700, cleared afterwards), and proves it opens with this
   node's own key and belongs to this node. Nothing is changed.
3. "Restore settings from this copy" does the same, then runs the normal
   restore: an encrypted safety copy of the current settings first, files
   replaced one at a time, and everything put back if any step fails. Local
   automatic backups do not have to be on. Services pick up files when they
   next reload.

Remote names are never used as paths: the page sends a timestamp id, the node
looks it up in its own fresh listing, and downloads are size-capped. No
credentials are ever returned to the page.

**If the node lost its key.** Copies cannot be opened without the key saved
in `/var/lib/asrplus-settings-backup/encryption.key` on the node that made
them. If it is missing, the page says so plainly and changes nothing; ASRPlus
never makes a replacement key to try to read an existing copy. A copy that
fails authentication (damaged, other key, or from another node) is refused the
same way. Put the saved key back as root, or accept that those copies are lost.

Alerts (optional, off unless network Alerts are on): the master raises one plain-English
alert per node, through the existing Alerts channels, quiet hours and reminders, when
an enabled backup failed, did not run at its node-local hour (judged on the node's own
clock after a 75-minute grace), or its backup check stopped reporting; a "cleared"
notice follows on recovery. Nodes with backups off raise nothing, and a newly enabled
node is given 25 hours to save its first copy. It reads only the status the master
already keeps and can be switched off under "A settings backup fails or is missed".
