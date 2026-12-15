# Native backup-driven bridge recovery (#127)

The encrypted recovery wrapper selects the native write-ahead installation path for Standard DMR/YSF/P25/NXDN/M17, a single missing Unified Net backend, and ASR-only adoption of an already enrolled Beacon transport. Zello retains its separate qualified recovery transaction. Ordinary native Beacon re-adoption, legacy keying upgrades and verified staged enrollment also use the native journal; unrelated wizard and container provisioning are unchanged. Native portable restoration verifies enrolled Beacon and isolated Zello using their own exact lifecycle ownership records and active service evidence, not fabricated generic manifests. A disconnected Beacon room does not prevent metadata-only restore; this is not transport or audio qualification. Other bridge ownership or service failures still block the entire native portable restore.

Before recovery of a digital runtime, stage its pinned dependencies separately as the native administrator if the verified runtime cache or installed dependencies are missing:

```sh
printf '%s\n' '{"mode":"p25"}' | sudo /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py prepare-native-runtime
```

Substitute only dmr, ysf, p25 or nxdn. This prerequisite can install dependencies; it does not create a bridge or carry credentials. The subsequent recovery apply refuses unstaged dependencies rather than changing packages inside the journaled transaction. The runtime cache must be root-owned, private and free of writable or linked entries. Its manifest must cover every regular file; upstream binaries and downloaded configuration templates must also match the pinned upstream checksums. Generated broker passwords are hashed via a private temporary file instead of a command-line password argument. No credential is supplied on the command line.

During installation the private journal records original bytes, mode and ownership, exact proposed outputs, and service-change intent. DMR ownership and creation-intent writes are included. Normal setup and native portable backup recovery refuse further operations if an interrupted native journal is present. The setup lock rejects linked, unowned or writable lock files; native recovery is refused inside containers or on a host with a container provisioning profile. Only a native root administrator may invoke recovery, under the existing setup lock:

```sh
sudo /usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py recover-native-install
```

Use this only on the affected isolated or explicitly authorized target, after the installer has stopped. Recovery refuses unknown file changes or corrupt pre-images instead of overwriting unrelated edits. It checks every affected service before modifying any service or file, and permits a bounded wait for outstanding systemd start/stop/reload jobs. If a unit fails to reach an inspectable state, retain the pending journal and investigate before retrying. Preserve the journal if recovery fails. Before the commit boundary it restores the recorded file and service states; an Asterisk restart is attempted only if the installation recorded a radio mutation. For a committed Net backend it instead resumes forward: verified first-mode activation or verification that the added inactive backend remains stopped. The same operation may be retried after interruption. An existing selected Net mode, its shared radio configuration, and its link state are not changed by an inactive add. A first M17 backend remains stopped until its separate qualification passes. Successful transactions retain private journal evidence. Recovery previews bind the actual installer-selected doorway, destination primary identity, expected bridge mapping and active Net mode. Apply is credited only when the installed configuration preserves the prior mappings and the installer returns the exact confirmed node and a backup reference. These commands are intentionally not in the web sudo allowlist.

## Qualification boundary

Offline fixtures simulate abrupt interruption at file and ownership-record boundaries and test the service restoration adapter. They are not live SIGKILL, reboot, network, or service qualification. The Net journal now retains a forward-reconciliation phase through activation, and YSF catalog rendering belongs to the same file transaction. Offline tests cover precommit rollback, interrupted postcommit resume, selected-mode preservation, service readiness, and conflicts. An additional separate-process fixture suite exercises 30 prepare/partial-write/rollback-resume cases across the six installers and 10 first-mode/inactive Net forward-completion cases. These fixtures deliberately exit at transaction boundaries; they are not live SIGKILL or reboot qualification. Both suites and the four-mode runtime cache integrity tests are included in the release build gate. Live acceptance of that path remains required. Live credential-dependent Standard/Net DMR, Beacon and Zello backup-driven provisioning remain release gates. No earlier audio evidence is discarded unless runtime/media configuration changes.

On 2026-12-04, the integrated `265ff04` package passed actual isolated
hard-process recovery for credential-free Unified Net YSF and Standard P25.
The Net process was sent `SIGKILL` after its ASR configuration write; recovery
verified exact rollback while the selected P25 Net backend remained active.
The Standard process was sent `SIGKILL` after all four service intents and an
Asterisk mutation were durably recorded; recovery restored config.json,
rpt.conf and modules.conf byte-for-byte, removed the partial runtime and left
the existing services healthy. The same target also completed backup-driven
inactive Unified Net NXDN provisioning without changing the selected P25 mode
or shared radio files. This evidence does not qualify DMR, Beacon, Zello,
external audio, or the browser workflow.

Do not merge #418 until these gates, exact-head owner approval, and the full release gate pass.

## Verified upstream bundle qualification

On an unprivileged development machine with the required build dependencies already installed, prepare and verify the pinned DMR, YSF, P25 and NXDN runtime bundles into a new private scratch directory. Do not install packages on the development host for this test. Run the existing digital render/install self-tests and the optional `scripts/asr-native-verified-bundle-self-test.py <verified-stage-root>`. The optional suite uses the real verified installer file specifications for both Standard and Net recovery, tests an interruption at the final installation record, restores every original managed file and metadata, and checks a clean retry and preserved Net selection. It never executes the radio binaries or manages services. It is deliberately separate from the normal release gate, which must not depend on access to upstream runtime downloads.


## Beacon upstream integration boundary (#432)

The candidate supports ASR-only adoption of an already enrolled, active,
locally verified Beacon 1.1.8+ runtime with ASR attribution and unchanged
radio transport. Do not supply a replacement key for adoption.

Fresh backup-driven installation is restricted to the existing node-specific
QA authorization and default private node 1977. The official installer selects
the USRP endpoints; the activation preview binds and collision-checks the
observed protected vendor settings. The first
encrypted preview reports `beaconStage: vendor`; provide a fresh authorized
key locally and explicit vendor download consent, without restart approval.
Apply returns `installed: false`, `activationRequired: true` and does not
change the ASR configuration. Use an operator-owned private temporary input
on tmpfs; remove the key-bearing request after use. Do not put a key in chat,
the archive, command arguments, or any ASR journal.

Prepare a new private request without a key, with explicit restart approval,
and repeat the encrypted preview/apply. The preview reports
`beaconStage: activation`. Its confirmation is distinct from the vendor
stage's confirmation. The official vendor command configures the transport;
only after live transport verification does the ASR journal commit the card
and enrollment. The journal excludes vendor configuration, binaries and
units, including their prior contents.

An interruption before vendor transport verification requires administrator
review; do not retry or claim vendor rollback. Once transport is verified,
a private credential-free marker binds the exact radio configuration,
destination configuration hashes and metadata, and intended ownership.
The native administrator's recovery command first reconciles a pending
ASR journal, then verifies and completes the exact enrollment without a
vendor operation or Asterisk restart. Unknown changes, unverified runtime,
or a retired QA authorization stop recovery. No production qualification is
implied. Actual staged installation and controlled interruption acceptance
are still required on an authorized isolated destination. The original
direct-installer interruption fixtures do not qualify the official workflow.
