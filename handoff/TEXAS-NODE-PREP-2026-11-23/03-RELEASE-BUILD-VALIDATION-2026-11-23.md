# Release Build Validation Update

Date: 2026-11-23 (America/Phoenix)

## Completed after the original handoff

- Corrected SSH client config target permissions: the symlink
  `/etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf` points to
  `/usr/lib/systemd/ssh_config.d/20-systemd-ssh-proxy.conf`, whose actual
  owner/mode is `root:root 0644`. The symlink's `777` mode is normal and is not
  the permissions check that caused SSH to reject the target.
- Both SSH aliases `mac` and `mac-vpn` connected successfully in BatchMode.
- Transferred the complete 17-file handoff folder to the Mac Desktop as
  individual files (not a ZIP). All 17 destination checksums passed.
- `pnpm install --frozen-lockfile` succeeded using the existing verified
  pnpm store and lockfile; no lockfile changes were needed.
- `./build-release.sh` completed successfully, including the regression suite
  and production frontend build.
- Release archive created:
  `release/allscan-reimagined-1.0.0-beta.8.6.1.tar.gz`
- Archive SHA-256:
  `cb0f5da641b82c2788566e99d0cb66059d429def19cff5214bbd07ecbdffa56a`
- Archive checksum verification passed from the `release/` directory.
- `qa/disposable-node/asr-vm-cycle.sh doctor` reported KVM/libvirt ready,
  immutable ASL3 template present, and disposable test VM present.

## Still not qualified / blocked

Issue #129 remains OPEN and `releaseQualified=false` / `publicationApproved=false`.
The last structured validation report records 38 PASS and 7 NOT_TESTED checks.
Outstanding items include the Beta 8.5.1 upgrade baseline mismatch, bridge
configuration preservation in a fixture, Zello protocol qualification,
#192 idle-session recovery, dashboard theme coverage, low-memory testing, and
excessive-CPU testing. The report also retains the explicit owner publication
approval blocker.

The disposable VM and upgrade VM were already running during this inspection;
they were not restarted, modified, or destroyed. No production node was
contacted or changed. The newly generated archive is a local release candidate
only and is not approved for publication or deployment.

## Texas and UK status

Texas 674984 remains undeployed and awaits KJ5IRQ's approval. UK remains
planned — not yet validated. The release build passing does not qualify either
node for production.
