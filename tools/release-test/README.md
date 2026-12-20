# ASRPlus two-node release test (development only)

Run from Josh's libvirt development host with **only** the already-running
`asr-beta-test-641893` (master) and `josh-asl3-dev-1` (member). Reserve both
through the normal development workspace process first; no other work may be
using them. The script never starts, stops, clones, snapshots or redefines a
VM. No hub, production node, public AllStar connection, RF/audio call, or
Johnny node is a test target.

## Before running

- Both guests must be idle, have stock supported ASL3/Asterisk and working ASR,
  and be free of existing ASRPlus installs/settings/leftovers. The script
  deliberately refuses even an inactive pre-existing ASRPlus rather than
  deleting someone else's settings. It also refuses protected node sections,
  non-stock diversions, active channels and unexpected rpt.conf ownership.
- On the dev host, use existing SSH credentials and trusted host keys for
  both guest IPv4 addresses. The SSH user must already have noninteractive
  sudo. Do not disable host-key checking or change sshd to run this.
- Read `virsh list --all`, the current workspace assignment, and
  `virsh domifaddr <allowed-domain> --source agent` for each guest. Use their
  actual private IPv4 addresses and the member's actual local AllStar node
  number. The script revalidates address and MAC with libvirt and inside SSH
  on every command. Master must route directly to the member using its guest IP.
- Build the package from the exact candidate revision in its own checkout:
  `asrplus/package/build-test-package.sh /path/to/private/output`.
  Use the accompanying SHA256 digest (or independently trusted digest for
  an externally produced candidate). Do not use a package of unknown origin.

From repository root:

```sh
python3 tools/release-test/release_test.py \
  --package /path/to/asrplus-test-VERSION.tar.gz \
  --sha256 SHA256_FROM_TRUSTED_BUILD \
  --master-ip MASTER_GUEST_IPV4 --member-ip MEMBER_GUEST_IPV4 \
  --ssh-user EXISTING_DEV_SSH_USER --member-node MEMBER_LOCAL_NODE \
  --confirm-dev-only
```

No secret codes or remote stdout/stderr are printed. The plain PASS/FAIL table
and exit status reflect both product checks and cleanup. A failed prerequisite
stops further product tests; a FAIL is never converted to PASS by recovery.

## Coverage

- Independently verify both guests' sshd configuration and service, fresh SSH,
  ASR HTTP response and Asterisk node/module before and after installation.
- Create a fresh master and join just the member using the package's own
  enrollment and source-restricted, forced-command SSH. Wait for the actual
  master pull/status to show the member online. Read the network and live
  dashboard JSON as the real web-server user, not root.
- Apply an enforcing limit of one to both nodes through the master. Require
  diversion to preserve the original module, installed bytes/hash to match
  the shipped module, root:asterisk 640, config asterisk:asterisk 644 and
  actual Asterisk-user readability. This fails on PR #695's regression.
- Restart Asterisk via the packaged control, require the loaded module and
  running node, and check fresh live enforcement. A local admission-socket
  probe as asterisk uses the current runtime generation created by app_rpt
  to reserve one synthetic slot, get a capacity refusal for the second,
  release the first and admit again. All synthetic reservations are released.
  This tests live daemon enforcement and module integration, **not** RF or
  real external call signaling.
- In cleanup, turn capacity off locally on both nodes, restart and check
  original module and rpt.conf byte equality, module metadata, exact
  asterisk:asterisk 644, apt holds and no diversion. Turn ASRPlus off and
  uninstall it using the tested package; remove only residual ASRPlus paths
  proven absent before installation, and check services and clean baseline.
  Both guests stay running. Ordinary service/system journal history and
  timestamps naturally reflect the test, not a VM snapshot.

## Recovery and validation

The top-level script uses finally cleanup even after a failed assertion or
Ctrl-C/SIGTERM. If normal capacity removal fails, a separate FAIL remains in
the table and bounded recovery uses the run's root-only baseline for the
known stock diversion, rpt.conf and hold state. If any recovery or uninstall
fails, staging is retained on the affected guest and the script exits 1.
Do not rerun against that guest until the owner has reviewed the retained
`/var/tmp/asrplus-release-<run-id>` and completed recovery. SIGKILL, host power
loss or network loss can prevent automatic recovery. Never copy its config
backups or enrollment data into logs, issues or GitHub. No production fallback.

Offline checks (run from this folder, never touch the VMs):

```sh
bash -n guest.sh
python3 -m unittest -v test_release_test.py
```

A green offline test or GitHub CI does not certify the VM release gate. Only a
complete live two-dev-VM run with all rows PASS certifies that candidate.
