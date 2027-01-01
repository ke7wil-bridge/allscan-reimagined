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

## Docker nodes

A node whose ASR runs in Docker (`install.sh --docker`, member only) backs up the same way. It reads
and restores `/etc/asterisk` and ASR's config folder from the host folders that ASR's own
root-owned Docker profile names (`asteriskConfig`, `asrConfig`), and the archive still lists the
native names, so copies are interchangeable with a native node's. There is no ASR on the host, so
encryption uses the identical `asr-config-export.py` that the ASRPlus package installs under
`/usr/local/lib/asrplus/` (root-owned, covered by the package digest). The key stays in the node's
root-only backup folder. The installer adds a systemd drop-in (`ProtectHome=read-only`) to the
backup service, because Docker hosts often keep the Asterisk folder under `/home`. Full (Restic) backups are not yet supported on Docker nodes.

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

- **Windows / Samba share (SMB) and NFS share:** server name or IPv4 address,
  share (SMB) or exported folder (NFS), an optional folder inside it, and for
  SMB a user name, password, optional domain and the share version (3.0 by
  default; 3.1.1 or 2.1 for newer or older servers). Leave the user empty for a
  guest share. The share is mounted privately (root-only mount point in
  `/run/asrplus-share`, `nosuid,nodev,noexec,soft`, nothing in fstab) only while
  a copy, test, listing or restore step runs, then unmounted. The SMB password
  reaches `mount.cifs` through a short-lived 0600 credentials file, never a
  command line. Needs `cifs-utils` (SMB) or `nfs-common` (NFS), which ASRPlus
  never installs; without them the page says so. Full backups can use the same
  two destinations (restic runs inside the mounted share).
- **rclone remote** (Google Drive, Dropbox, OneDrive and others): enter the
  remote name and a folder. Set the remote up as root with `rclone config`
  (it does the cloud sign-in) and keep it in
  `/var/lib/asrplus-settings-backup/rclone.conf` (root, 0600). ASRPlus never
  asks for cloud passwords or tokens on the page and never installs rclone.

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
## Full backups with restic (optional, off by default)

A separate, bigger job: an automatic FULL backup of the node (not just its
settings) with restic, which gives encryption and de-duplication. Set it on
that node's own Settings backups page (master or member), in "Full backups with
restic"; the form stays hidden until the box is ticked. Administrator accounts
only; the root helper re-checks every field.

- **restic and rclone are optional tools.** ASRPlus only detects them and never
  installs them. Without restic the page and the master's light say "restic is
  not installed" in plain English and nothing runs. Install restic (and rclone
  if you use it) yourself, for example `apt install restic`.
- **Destination:** a folder or USB drive (same rules as off-node copies), an
  SFTP server (its own key, shown as a public key; first Test destination pins
  the server identity), S3-compatible storage (key ID and secret, write-only),
  or an rclone remote. For rclone, put the remote in
  `/var/lib/asrplus-settings-backup/rclone.conf` as root (0600); ASRPlus never
  asks for rclone passwords or tokens in the web page.
- **What is saved:** the whole node (`/`, one file system) except volatile or
  recoverable folders (/proc, /sys, /dev, /run, /tmp, /var/tmp, /var/cache,
  mounted drives, /mnt, /media, /srv) and this feature's own secrets
  (`full-*` files in the backup directory).
- **Schedule:** once per node-local day, starting at the hour you choose
  (default 04:00), in node local time. The service ticks every 15 minutes, runs
  at the lowest CPU and disk priority, and turning the box on does not start a
  backup straight away; the first one runs at the next scheduled hour.
- **Retention:** keep the most recent N, one per day for N days, one per week
  for N weeks (defaults 3 / 7 / 4). Old backups are pruned from the destination
  after each successful backup; a cleanup failure never fails the backup.
- **Retries:** at most 4 runs per node-local day, at least 20 minutes apart; after
  that it stays "Failed" until the next day. A failed full backup never changes,
  delays or blocks local settings backups (separate service, lock and files).
- **Secrets:** the restic repository password is made on the node, kept
  root-only (0600) in `/var/lib/asrplus-settings-backup/full-restic-password`,
  and never replaced. It reaches restic only as a root-only file path. Storage
  keys reach restic only through environment variables. Nothing secret is put on
  a command line, logged, shown on the page, or placed in the status file, the
  member report or the master's status feed. Keep a copy of the password somewhere
  safe (as root, at the console): without it the backups cannot be opened.
- **Status:** `/var/lib/asrplus-settings-backup-status/full.json` (state: off,
  restic not installed, waiting, running, saved, failed; node-local times). The
  master's page shows a light per node once any node has it on. Failures raise
  the existing "A settings backup fails or is missed" alert (one plain-English
  alert per node, with the usual quiet hours, reminders and "cleared" notice):
  failed, restic missing, stopped reporting, or no good backup for two days.
- **Test destination** creates the encrypted repository if it is not there yet
  (and nothing else).

Restoring a whole node from a full backup is a manual runbook (below), not a
button. Offline tests use fake restic and rclone programs; a separate test runs
the real restic program against a throw-away local repository (backup, list,
retention, wrong-password refusal). It has not yet been run against a live node
or a remote destination.

### Whole-node restore runbook (manual, as root)

Use this only when a node is lost or its disk was replaced. ASRPlus never does it
for you, and nothing here is run automatically.

1. Install the same operating system release and the same node hostname on the
   new disk, plus `restic` (and `rclone` if that was the destination type).
2. Get the repository password. It is the file `full-restic-password` in
   `/var/lib/asrplus-settings-backup/` on the old node. Without it the backups
   cannot be opened. Keep a copy somewhere safe, away from the node.
3. Point restic at the destination. Folder or USB: `<path>/<hostname>`. SFTP:
   `sftp:user@host:<directory>/<hostname>`. S3: `s3:<endpoint>/<bucket>/<prefix>/<hostname>`.
   rclone: `rclone:<remote>:<path>/<hostname>`. Storage keys go in the
   environment (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`), never on the
   command line.
4. List and choose: `restic -r <repo> --password-file <file> snapshots --tag asrplus-full`.
5. Restore into an empty folder first and look before copying:
   `restic -r <repo> --password-file <file> restore <id> --target /srv/restore`.
6. Copy what you need into place (or restore with `--target /` on a freshly
   installed node you are rebuilding), then reboot. Re-check the machine ID:
   settings backups are bound to it and will be refused on a different one.
7. Confirm Asterisk, ASR and ASRPlus services are running, then turn full
   backups back on from this page so a new schedule starts.

Alerts (optional, off unless network Alerts are on): the master raises one plain-English
alert per node, through the existing Alerts channels, quiet hours and reminders, when
an enabled backup failed, did not run at its node-local hour (judged on the node's own
clock after a 75-minute grace), or its backup check stopped reporting; a "cleared"
notice follows on recovery. Nodes with backups off raise nothing, and a newly enabled
node is given 25 hours to save its first copy. It reads only the status the master
already keeps and can be switched off under "A settings backup fails or is missed".

## Back up now (optional, only while that backup is on)

Two buttons on this node's own Settings backups page, administrator accounts only
("Back up settings now" under This node; "Back up this node now" under Full
backups). They are hidden, and refused by the root helper, while the matching
backup is off (or restic is missing for full backups).

A click makes the root helper leave one small request file in the root-only
backup directory and start the existing service (`systemctl start --no-block`);
nothing new runs as root and no new sudo rule is needed. The service uses the
request once: it ignores the hour, the once-a-day rule and the retry limits for
that run only, then goes back to its schedule. Settings backups still keep only
the configured number of copies. A request nobody picks up expires after 30
minutes. At most one request per kind every 10 minutes; a full backup that is
already running is never started twice. The page shows plain-English progress
(waiting, running, done, failed) and the node-local time of the result.

## Restore settings from a full backup (optional, administrators only)

Per node, on that node's own Settings backups page, under "Restore settings from
a full backup". The section appears only once full backups have been set up on
the node (a saved destination) and restic is installed; nothing runs until an
administrator clicks. Nothing is restored automatically.

1. "Show full backups" lists this node's snapshots (newest first, at most 30,
   node-local times) from the saved destination, using the same root-only
   password, credentials and pinned SFTP identity as the backup job. The page
   sends only a 12-character snapshot id; the helper looks it up in its own
   fresh listing.
2. "Check this backup" restores only the settings files into a private staging
   folder (`full-restore-staging`, 0700, cleared afterwards), compares them
   with this node by content, and shows how many differ and which files. It
   changes nothing.
3. "Restore settings from this backup" asks for one plain-language confirmation
   (the helper also requires `confirm: true`), stages again, saves a safety
   snapshot of the current settings to the same repository (tag
   `asrplus-prerestore`, last three kept), then replaces the differing files one
   at a time keeping owner and mode. If any step fails every changed file is put
   back and the page says so. Services pick up files when they next reload.

**Scope.** Only the settings the local settings backup already covers: ASR
`config.json`, `secrets.json` and `station-map-cache.json`, the listed ASRPlus
settings files, `asrplus-network.json`, `asrplus-agent.json`, and Asterisk
`*.conf` / `custom/*.conf`. restic is asked for exactly those paths, links and
special files in the staging folder are deleted, and the same allow-list used for
settings backups filters what is applied. The operating system, other programs,
signing and SSH keys, logs and data are never overwritten. A restore of anything
wider is deliberately not offered; use restic directly.

The restore is refused while a full backup is running, when restic or the
repository password is missing (a replacement password is never made), or when
the destination cannot be reached; each says so in plain English and changes
nothing. Offline tests use a fake restic only; it has not been run against a real
restic repository or a live node.
