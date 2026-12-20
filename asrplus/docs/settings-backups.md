# Node settings backups — draft integration slice

This is a local node engine, not a full disk backup. It is disabled by default.
A local administrator opts in once and chooses retention (1–30; default 7).
The proposed timer checks daily at 03:00 local time, with a small randomized
delay and missed-run catch-up. A saved copy is dated in UTC.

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

## Integration follow-up (required before shipping)

The package's assembler automatically includes the new Python module,
systemd templates, and status page. The explicit installer/upgrade unit lists,
signed policy registry, member status transport, shared navigation and web
sudoers are being modified by the merge stack. Do not edit those in parallel.
After the stack lands, rebase and wire the timer (install, enable on setup,
disable on removal, retain off-by-default), root-owned public status directory,
signed per-node setting and status projection, and authenticated admin toggle
and preview route. No node installation or service activation was done here.
The direct local admin status page is /asr/asrplus/settings-backups/;
it is intentionally read-only and not yet linked in the menu.

Candidate local commands, on an approved test node only after integration:
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py enable --keep 7
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py status
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py preview <listed-name>
  python3 -I /usr/local/lib/asrplus/asrplus_settings_backup.py disable

Full backups to removable media, remote server or cloud; central collection
of archive contents; actual restore and restore verification; alert integration;
and VM qualification are deliberately not implemented in this draft.
