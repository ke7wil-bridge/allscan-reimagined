# Issue #127 / PR #418 Zello qualification — 2026-12-04

Candidate: `6a13c03cd42e45076922d3b53df71ebc5b148f89`, with the local recovery-evidence fix on `test/127-zello-qualification`.

Environment: `asr-qa-disposable`, a separate ASL3 Debian 12 libvirt guest. Its SSH host key was verified through the guest console. DMR and Beacon guests were not changed. The authorized legacy Zello session was stopped before the disposable session and restored after cleanup; the account was never used simultaneously.

## Results

- PASS — exact candidate package built; full release gate passed. Original archive SHA-256: `57d3b84160649ffa9885b7b7027de610de232ad21ab0e48fedfe4a10f2c461ab`.
- PASS — authorized external runtime detected from the root-owned local manifest and installed from the existing local images without fetching or modifying third-party source.
- PASS — encrypted mode-0600 backup created and authenticated; fresh destination credentials were supplied only through separate root-owned mode-0600 files and did not appear in result output.
- PASS — backup-driven preview bound Zello to destination node 1010; apply returned verified readiness and the durable installation ownership record.
- PASS — service active, enabled, `NRestarts=0`, channel online and ready; credentials were root-owned and group-readable only by the dedicated non-root service identity.
- PASS — actual SIGKILL during the installation `starting` phase left a durable pending journal; root recovery removed containers/files, restored configuration, and cleared the journal. A clean retry succeeded.
- PASS — killing the runtime container replaced the complete pair automatically in four seconds while the systemd service remained active.
- PASS — two reboots changed boot ID; after the final reboot Asterisk and Zello were active, Zello was online/channel-ready, and node 1010 loaded. DHCP address change was handled only after console host-key verification.
- PASS — exact owned-resource retirement removed node 1010, credentials, ownership record, service, containers, journals, and the dedicated firewall fence while preserving Asterisk, Apache, Docker, and the destination configuration.
- PASS — existing bidirectional audio acceptance from the unchanged isolated runtime/media path remains applicable: outbound audible audio and inbound PCM/TX/talker evidence were qualified on 2026-12-02. This change only corrects recovery evidence returned to the wrapper and does not change media configuration.
- PASS — focused backup/Zello tests and the full release gate passed after the fix.

## Defect corrected

The live Zello install succeeded but PR #418 rejected it because the recovery wrapper required the legacy installer `backup` field. The isolated transaction intentionally returns a durable ownership record instead. The installer now returns the exact record path, and the wrapper accepts only that fixed Zello path as recovery evidence. Regression tests reject missing or alternate paths.

## Cleanup and remaining gates

The disposable installation was securely retired and the authorized legacy Zello service was restored active. Private QA credentials and evidence remain outside Git under the host's mode-0700 QA report tree. No production deployment, merge, publication, or remote update was performed.

Remaining PR-wide gates are outside this Zello assignment: other protocol live acceptance, exact-head owner approval, and final CI for the new local commit.
