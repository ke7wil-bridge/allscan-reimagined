# Beacon upstream installation contract (#432)

Audit date: 2026-12-04. Baseline: main ab9fb01; also reviewed the open #418
backup/provisioning branch. This is an implementation plan, not release evidence.

## Confirmed upstream behavior

Reviewed the current QSO One dashboard and linking guides and fetched the
original installer over HTTPS without executing it.

- https://qso1.net/guides/beacon-dashboards: panel installs and updates must
  fetch the official installer fresh; pass the operator's own key followed
  by `-panel asr`. Minimum runtime 1.1.8. The vendor persists its own
  panel attribution; ASR must not retain the key.
- https://tiles.qso1.net/beacon-link/install.sh: selects architecture,
  downloads the runtime and SHA256SUMS and checks the digest, then invokes
  the vendor install command with the key and remaining arguments. No
  separate signature verification is documented in the inspected script.
- https://qso1.net/guides/beacon-linking: native AllStar setup documents
  the installer, a separate vendor Asterisk apply step and an explicitly
  timed Asterisk restart. It describes private node 1977 and automatically
  selected audio ports. Do not assume current ASR fixed endpoints are
  accepted by the new installer.
- The dashboard guide documents the runtime.version field in local status,
  a local root-only control socket, and an optional read-only HTTP feed.

## Audit findings

- scripts/asr-bridge-setup-beacon-install.py: fresh install directly fetches
  an ELF and constructs vendor config and unit; update replaces the ELF.
  Both must be replaced with the official installer flow.
- The current planner assumes a selected private node (default 1006),
  fixed USRP ports 34001/32001 and an exact vendor-marked rpt.conf block.
  New upstream allocation behavior must be reconciled with endpoint guards
  and existing installed/adopted nodes; do not rewrite vendor artifacts.
- Lifecycle uninstall currently snapshots the entire vendor configuration
  in ASR backups. Existing backups must be inventoried safely without
  reading keys into output. No automatic deletion of recovery material
  without an approved migration/retention policy.
- PR #418 native-install-journal allows the vendor config as a managed
  output and can persist its contents. Exclude secret-bearing vendor
  config from ASR durable snapshots/journals/exports. Requalify recovery
  and require a fresh authorized key for backup-driven fresh installation.
- Update UI does not request a fresh key. Fresh install uses a password
  field, but failure, retry, cancellation, request logging, cache and
  browser persistence require explicit secret-leak testing.
- No tracked vendor binary filename found on main by filename audit;
  release artifact inventory still required. Adopted runtime must not be
  claimed or overwritten by ASR.
- Baseline fixture tests asr-beacon-install-self-test.py and
  asr-beacon-setup-self-test.py pass; they test the old implementation
  and do not demonstrate compliance.

## Design gates

1. Confirm the vendor-supported way to preview/choose or preserve the
   existing ASR private node and USRP endpoints, and the supported removal
   and rollback procedure that does not restore stale Asterisk files over
   other bridges. Confirm update side effects and service restart behavior.
2. Confirm whether the installer has a non-argv secret input option and
   how to avoid process/audit log exposure. The documented argv interface
   is transient but inherently visible to sufficiently privileged process
   inspection; never pass a key through a shell command string or sudo
   command audit. Invoke from the authorized root helper, with controlled
   environment and generic errors; do not expose installer output.
3. Design ASR-only rollback state plus vendor-owned recovery, without
   making durable ASR copies of the key or runtime. If an interrupted
   vendor operation cannot be safely recovered, refuse further changes
   and request operator/vendor recovery rather than claim exact rollback.
4. Wire fresh install/update and restore to the same upstream path.
   Verify fresh vendor version >= 1.1.8, attribution, local endpoint
   inventory, authorized controls and live transport. Test denial,
   repeated update, collision, failure, abrupt interruption, synthetic
   secret leakage and actual bidirectional audio on isolated QA.
5. Coordinate #418 before merging its Beacon provisioning or qualifying a
   release. No production installation, update, restart or real key use
   in this audit.

## First implementation slice

The development branch now contains an official-installer invocation primitive
and minimum-version predicate. Mocked tests verify a fresh HTTPS fetch for
each invocation, unchanged script bytes, key followed by `-panel asr`, fixed
environment, discarded vendor output, and sanitized timeout/failure results.
The old binary downloader is disabled, and live fresh install, update and
uninstall explicitly fail closed while the vendor endpoint and rollback
contract remains unqualified. Existing adoption and detach are not disabled.
The old binary/config-writing fixture transaction is not a supported live
install path. Vendor-owned files are excluded from new ASR transaction backup
manifests; this does not retroactively sanitize historical backups or #418.
All five supported Settings controllers clear the key upon dispatch, even
if installation fails. These are partial changes, not a release candidate.

## MasterHub acceptance candidate

Operator selected Netoholics MasterHub (674982) for later live acceptance.
Read-only inspection: 1.1.6, active, connected, ASR bridge node 1006 with
USRP 34001/32001, enrolled as adopted (not ASR-owned), vendor config mode
0600, no panel field. Auditd inactive is not proof that command arguments
cannot be logged by another mechanism. No key was read into tool output.

The browser now offers Check Beacon Status on all supported Settings versions.
It reports only version, minimum-version compliance, connection freshness,
ASR panel attribution, credential file protection and ownership. Runtime
changes remain visibly blocked until qualified. The eventual adopted-runtime
update must use explicit operator consent without transferring ownership or
enabling uninstall. First test this flow on an isolated fixture/VM and only
then on MasterHub in an approved maintenance window. No production changes.

## Isolated adopted-update transaction

The official-update transaction is exercised with a simulated vendor on a
MasterHub-shaped adopted fixture. It requires fresh consent, a matching
preview and an operator key, compares ASR/Asterisk fingerprints and local
vendor transport settings before/after, preserves the original ownership
record, and requires version, attribution, connection and local transport
verification. An interruption or failed post-check retains a private,
credential-free pending marker and blocks repeated attempts. No claim of
vendor rollback is made. Tests cover repeat update, rejected requests,
endpoint drift, verification failure and interruption. This is fixture
qualification only: the live lifecycle dispatch is still blocked.

## Real upstream installer preflight — isolated VM

Created dedicated disposable overlay guest asr432-vendor-qa from the
powered-off clean ASL3 template, with its own private NAT network.
Asterisk and Beacon were inactive and no Beacon executable/configuration
was present. The guest downloaded the unmodified official installer over
HTTPS directly from QSO One (3693 bytes on 2026-12-04). Executed it with no
link key: it rejected the request and returned nonzero. Confirmed no
Beacon executable or config appeared and no Beacon service started.
This is a real negative test, not successful installation or upgrade.
No existing QA guests, MasterHub services, or production credentials
were used.

Positive installer and audio acceptance need an authorized, separate QA
link supplied by its operator through a protected entry point. Do not
copy the MasterHub key to the VM or submit it to issue/PR/chat logs.
MasterHub may be used for the approved final in-place update only after
the isolated gates, or if the owner explicitly changes the test plan.


## Live QA checkpoint — 2026-12-04

This supersedes the earlier blocked-dispatch and fixture-only status above.
On authorized Test Node 641893, the official 1.1.8 installer, separately
approved activation at private node 1977 (USRP 34001/32001), repeat
official same-version update, and owned-runtime removal all passed live
acceptance. Removal restored the prior Asterisk configuration and removed
the vendor executable, service, card and ownership record. Bidirectional
audio was observed; intermittent mid-transmission audio loss was separately
reported to upstream. The latest reinstall and Connect/Disconnect controls
passed. Automatic Settings refresh and absence of a spurious unsaved-change
warning were operator-confirmed. Both automatic and deferred activation
browser fixtures passed on each controller from 1.02 through 1.06.

Normal integrity repair is active on the test node, pinned to the QA-only
authority /opt/allscan-reimagined/qa-authority-432-307d3ff. The live-install
QA authorization file has been retired; further lifecycle changes are
blocked. Remove/reconcile the QA authority pin before a future packaged
upgrade. The published QA release directory itself was not modified.

The separate, already-merged native talker identity resolver was reconciled
on 641893 and, with explicit operator approval, MasterHub 674982, including
its local installed integrity-repair source. Both live callsign checks
passed. No Asterisk or Beacon restart was required for that hotfix; only
MasterHub's ASTAPI collector was restarted. This was not a deployment of
the new Beacon installer on MasterHub.

The integrated candidate now parses the vendor-selected loopback USRP
endpoints from the protected vendor configuration after the official install,
binds them into the activation digest, collision inventory, Asterisk block,
ASR card and enrollment record, and refuses endpoint ownership drift. Offline
regressions cover an externally owned adopted runtime on nondefault private
node 1006 with vendor-selected ports 35111/35112, repeated official update,
unchanged external ownership, collisions, invalid non-loopback endpoints and
post-update drift. The pre-vendor stage no longer treats the historical
34001/32001 pair as reserved because upstream explicitly selects unused ports;
the separate activation preview checks the actual selection. This is fixture
qualification, not a live nondefault-endpoint update.

Remaining release gates: live vendor-selected/nondefault endpoint
qualification, actual adopted version upgrade (the live update was a
same-version rerun), package inventory and leak checks, and PR #418 integrated
acceptance. The backup workflow must use a fresh authorized
key, preserve only ASR-owned recovery data, and never snapshot vendor
configuration or executables. An interrupted upstream operation that
cannot be verified must stop for review rather than claim rollback.
Do not lift the lifecycle QA gate or merge/release on the basis of the
current restricted QA acceptance alone.
