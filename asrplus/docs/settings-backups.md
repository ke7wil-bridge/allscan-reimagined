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
without exposing any values, never writes source files, and does not offer an
apply/restore command. Files present only on the target would be left alone.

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
There is no web backup preview or restore action.

Local diagnostic commands, on an approved test node only:
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py enable --keep 7
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py status
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py preview <listed-name>
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py disable

Full backups to removable media, remote server or cloud; central collection
of archive contents; actual restore and restore verification; alert integration;
and VM qualification are deliberately not implemented in this draft.
