# ASR configuration recovery — staged implementation (#127)

## Current scope

The existing version-1 local configuration export remains compatible.
It contains config.json and, when present, secrets.json and station-map-cache.json.
Legacy archives are mode 0600 but **not encrypted**. Prefer the new
authenticated encrypted format for any backup containing credentials.
Never place backups in a web directory, issue attachment, email, or diagnostic
bundle. Legacy archive checksums detect corruption, not authenticity.

## Encrypted local backups (development only)

Requires the distribution's `python3-cryptography` package. The release build
also requires this dependency to run the encrypted backup tests. If encryption
support is unavailable, the encrypted command fails closed; it never writes a
plaintext fallback.

    python3 scripts/asr-config-export.py --encrypted --output /private/path/backup.asrb --version VERSION
    python3 scripts/asr-config-export.py --encrypted --inspect /private/path/backup.asrb
    python3 scripts/asr-config-export.py --encrypted --preview /private/path/backup.asrb --version VERSION

The passphrase is entered without echo on a terminal, twice when exporting,
never as a command-line argument or environment variable. Use a unique, strong
passphrase of at least 16 characters and store it separately. There is no
passphrase recovery. Encrypted backups use AES-256-GCM with a random 96-bit
nonce, a random 128-bit salt, and scrypt (N=131072, r=8, p=1). The versioned
envelope header is authenticated; plaintext archive contents are handled in
memory, not written to a temporary plaintext archive. Protect host memory,
swap, crash dumps, and local recovery files as well. The existing unencrypted
export remains available for compatibility and must be handled as sensitive.

The encrypted format supports inspection, compatibility preview, and the
limited display-only recovery described below. It does not restore credentials
or full bridge configurations. A display recovery's local pre-restore copy is
still unencrypted and requires protected storage. Native and container
qualification and security review remain required.


The command below validates an archive without extracting any files:

    python3 scripts/asr-config-export.py --inspect /private/path/backup.tar.gz

A read-only comparison additionally checks the target ASR version, platform and
node layout:

    python3 scripts/asr-config-export.py --preview /private/path/backup.tar.gz --version VERSION

VERSION must be the actual installed version; the current preview does not
independently verify it. The preview is not clearance to restore all settings.

## Selected Favorites and offline recovery

Encrypted exports can include explicitly selected canonical Favorites INI files
from /etc/allscan, plus the existing favorites-user.json metadata if present.
For example, append --favorite favorites.ini to the encrypted export command.
Repeat --favorite for additional files. The full metadata file is preserved;
unselected INI files are not included. No automatic discovery or modification
of legacy Supermon sources is attempted. This does not replace #408's upgrade
preservation work. The schema-2 archive is accepted only when authenticated
and encrypted. Selection and size limits apply.

For recovery to an offline, newly created directory inside an operator-owned
private directory (0700), use:

    python3 scripts/asr-config-export.py --encrypted --stage-recovery /private/path/backup.asrb --destination /private/path/new-recovery

This recovers the validated bytes, including credentials, as private plaintext
files (0600). Use trusted encrypted storage. It never overwrites an existing
destination, installs services, or applies live settings. A recovery-complete.json
receipt is written last; an interrupted directory lacking that receipt must
not be considered complete. Compare the receipt's checksums before using the
recovered files. Full live restoration and migration remain disabled.
Snapshot rereads can detect concurrent Favorites changes but do not yet provide
a single lock across all independent ASR and Favorites writers.

## Settings integration

System & Recovery provides Configuration Backup & Recovery in AllScan
v1.02-v1.09. An authenticated administrator on HTTP or HTTPS can download an
encrypted configuration archive, select canonical Favorites, validate an
existing .asrb archive, preview display restoration, and explicitly confirm
the three supported display preferences. Browser actions require independent
forms, same-origin checks and session-bound CSRF tokens. They never submit
ordinary unsaved Settings values.

Backup creation uses the installed release version and fixed configuration
paths. The unprivileged helper returns only encrypted archive bytes; no
server-side plaintext archive is created. Validation reports version, creation
time, bridge count and platform. Passphrases travel through a private pipe,
never command arguments, URLs, or validation output. Normal PHP upload
temporary-file handling applies; review server request logging before use.
Both browser download and inspection are limited to 8 MB, subject to PHP
upload limits. A shared lock and command timeout bound concurrent operations.

On HTTP, passphrases and the required administrator password confirmation are
combined in one randomized browser-side RSA-2048 OAEP (SHA-1/MGF1) transaction.
SHA-1 is used only by OAEP for compatibility with the supported PHP OpenSSL
API, not for signatures or archive integrity; the archive retains AES-GCM
authentication. Only
ciphertext is submitted; the root-owned, web-group-readable private key stays
on the node. Chunk transaction IDs prevent captured administrator-password
blocks from being combined with an attacker-selected archive passphrase. The
archive itself remains AES-256-GCM encrypted and sensitive configuration is
never returned as plaintext. Incorrect passwords, malformed ciphertext,
missing keys and missing dependencies fail closed. HTTPS remains compatible;
it provides authenticated transport and may use the same envelope.

This HTTP mechanism protects against passive capture of backup and account
passwords. It cannot authenticate JavaScript or the public key delivered over
HTTP, so an active network attacker can replace the page, steal entered
secrets or alter requests. Use HTTPS on shared or untrusted networks, verify
the node address, and do not ignore browser/network warnings. The terminal
utility remains an offline alternative, not a prerequisite. Native installation keeps its local RSA transport key in a separate root-owned
directory across updates and rollback. Container replacement may generate a
new transport key; reload Settings before submitting a protected request.
Neither transport key is needed to decrypt existing archives. Both container
build paths include the distribution archive-crypto package.

Display restore requires reselecting the encrypted archive and entering its
passphrase again after preview. A fresh preview digest, explicit confirmation,
and exact current-config checksum are checked before writing. Only the
header title, friendly-name preference and low-power mode are changed. A
private safety copy is made first; the replacement is atomic and retains
the normal Settings group and mode. Native installations must also qualify
the existing metadata repair behavior after a web-account write. No service
restart is requested.

Desktop, portrait-mobile and landscape-mobile markup fixtures exercise the
actual PHP section across all five compatibility versions. These fixtures
do not substitute for installed native or container HTTPS authentication and
upload/download acceptance.

## Server migration preview

An encrypted backup can be compared to a destination's existing configuration:

    python3 scripts/asr-config-export.py --encrypted --preview-migration /private/path/backup.asrb --version VERSION

This proposes source-to-target primary and private bridge node mappings by
matching stable bridge IDs and protocol roles. Unmatched target bridges are
marked for preservation. Missing target bridges, identity conflicts, ambiguous
shared transports, invalid node layouts and incompatible versions/platforms
are reported. No target settings, services, credentials or Asterisk files
are changed. The preview does not prove physical node availability, runtime
ownership, dependency compatibility or successful audio operation; all such
gates must pass before live migration can be supported.

## Native destination audit and portable recovery

On a native ASL3 destination, a root operator can run:

    python3 /opt/allscan-reimagined/current/scripts/asr-config-export.py --encrypted --audit-native-migration /private/source.asrb

The audit uses the actual installed release version, existing bridge ownership
manifests, marked Asterisk doorway checksums, loaded local nodes and systemd
unit state. It refuses incomplete lifecycle transactions and mismatched or
unverified ownership. It acquires the existing ASR maintenance and recovery
locks non-blockingly; missing empty writer lock files may be initialized.
It does not change configuration or services. New archives record the OS
distribution/version in addition to the kernel family and architecture.
Older archives without that evidence are still readable, but native portable
apply requires a confirmed matching distribution.

For an already provisioned native destination, run:

    python3 /opt/allscan-reimagined/current/scripts/asr-config-export.py --encrypted --preview-native-portable-restore /private/source.asrb

To apply, use --apply-native-portable-restore, the exact --confirm DIGEST
from the preview, and --safety-dir /private/recovery (an existing root-owned
0700 directory). For a different provisioned node use
--preview-native-portable-migration and --apply-native-portable-migration.
Both paths require the same ASR version and verified local ownership/service
evidence. The confirmation is tied to the original and proposed config,
archive contents, destination inode and observed readiness evidence. The
operator must keep the archive passphrase: the pre-image safety backup is
encrypted using it and written before the single atomic config replacement.

The live portable operation restores portable config fields, notification
preferences, bridge display labels/order, Standard Bridge Auto Connect holds,
and the user-controlled fixed-bridge watchdog preference. It preserves target-specific
bridge runtime settings, node assignments, endpoints and credentials.
Other archive members are reported as omitted. No Asterisk configuration,
service unit or external credential is installed, and no service restart is
issued. A native destination without provable ownership (including legacy,
externally managed or unsupported unified doorway layouts) is refused.
The offline prepared-tree workflow remains available. Protocol dependency
verification, real audio qualification, native/container installed-system
acceptance and bidirectional audio qualification are still open. Missing
runtimes can now be provisioned one at a time through supported installers.

### Missing Standard Bridge preflight

A native root operator may preview a missing source bridge using the existing
ASR setup planner:

    python3 /opt/allscan-reimagined/current/scripts/asr-config-export.py --encrypted --plan-missing-standard /private/source.asrb --bridge-id BRIDGE_ID --setup-input /private/setup.json

The root-owned private JSON file contains explicit destination choices, not
credentials. For DMR, YSF, P25 and NXDN provide integer node (1001–1998),
digitalId, destination and port, and a host string. M17 uses node, host, port,
reflector and module instead. Optional mode-specific fields are title,
digitalToAslGainDb, aslToDigitalGainDb, YSF name, NXDN identity, and DMR
hotspotEssid, timeslot and colorCode. The target callsign and main node come
from its existing configuration. The source archive identifies the missing
bridge and mode; no source endpoint, account, secret, service file or runtime
ownership is replayed. The actual setup planner checks the proposed target
node, endpoint allocation and local configuration. Existing cards and
unresolved lifecycle records are refused. The output is a redacted proposal
with the planner digest, not installation authorization.

The root operator can route one reviewed missing runtime through the existing
supported privileged installer. Put exactly one operation and its
destination-specific settings in a root-owned mode-0600 JSON file, including
fresh authorized credentials where the installer requires them:

    python3 /opt/allscan-reimagined/current/scripts/asr-config-export.py --encrypted --preview-native-runtime-recovery /private/source.asrb --runtime-setup-input /private/runtime.json
    python3 /opt/allscan-reimagined/current/scripts/asr-config-export.py --encrypted --apply-native-runtime-recovery /private/source.asrb --runtime-setup-input /private/runtime.json --confirm DIGEST

The operation schema is `{"schema":1,"operation":{"kind":KIND,
"bridgeId":ID,"payload":SETUP_PAYLOAD}}`. KIND is `standard`, `net`,
`beacon`, or `zello`; payload is the existing setup helper's reviewed request.
Standard Bridges are matched to the encrypted backup by stable ID and mode.
Unified Net Bridge requests install one missing backed-up mode per confirmed
operation, preventing one request from partially installing several modes. Beacon and
Zello are accepted only when their backed-up bridge is missing. Source
credentials, service files, endpoints, ownership records and Asterisk files
are never replayed. The destination planner checks nodes, ports, dependencies
and conflicts, and its digest is included in the password-authenticated
confirmation. Apply invokes one existing supported installation transaction,
then verifies the expected bridge mapping and the installer's private backup
or durable Zello ownership record. P25/NXDN broker credentials are
generated locally; DMR, Beacon and Zello require fresh authorized credentials
or an already enrolled destination runtime as applicable. Errors are redacted;
review the private bridge-setup audit log for details.

M17 installation deliberately leaves its connector stopped until reflector ACK
and bidirectional audio are qualified. Recovery reports the bridge as installed
with `provisioningVerified: false` and `qualificationRequired: true`; it never
promotes that safe stopped state to verified readiness.

Use the normal supported setup wizard instead when the input cannot be safely
constructed. Re-preview after every installation because destination state and
allocated resources change. The preflight and live path refuse orphaned
installation records, dedicated runtime
directories and DMR credential entries instead of adopting them. Its confirmation
binds the source configuration, destination identity and exact setup plan.

Recovery integration fixtures exercise the actual installers for all five
Standard Bridge modes with synthetic runtime assets and credentials and without
service management. Stale confirmations, injected installation failure, and
successful destination-specific installation are tested. Runtime source verification
is stubbed only in these isolated fixtures. DMR rollback now durably saves
the file pre-images (including ownership and mode), verifies restoration, and
removes only empty newly created directories inside the dedicated bridge root.
These local installer safety copies are root-private plaintext; protect them
and apply an explicit retention policy. Abrupt process loss recovery, production
runtime provenance for legacy installers, real dependency and service checks,
and bidirectional live audio remain unqualified. A successful live installer
health check is provisioning evidence, not bidirectional audio acceptance.

## Prepared-tree restore and migration execution

First recover the destination's encrypted backup into a new private offline
tree with --stage-recovery. The target receipt must match the exact existing
files; never point this operation at the running ASR configuration directory.
For same-node restoration, use:

    python3 scripts/asr-config-export.py --encrypted --preview-prepared-restore /private/source.asrb --prepared-target /private/prepared --version VERSION

After reviewing the file list and consequences, use --apply-prepared-restore
instead of --preview-prepared-restore, with --confirm DIGEST from that preview.
For a separately provisioned destination, use --preview-prepared-migration
and --apply-prepared-migration. The operator must first provision corresponding
bridges with the supported setup tools. Migration preserves destination node
and callsign, heading, service paths, endpoints, permissions, access policy,
runtime qualification and target-only bridges. Portable display and announcement
preferences, bridge labels and explicitly selected Favorites are copied.

To include portable QRZ and bridge client credentials, add
--include-credentials to both the preview and apply commands. A bridge's
client endpoint and account must match exactly; otherwise recovery is refused.
Target runtime credentials, MQTT credentials, TGIF sessions, externally managed
bridge sign-in, private ASRPlus login tokens, user/account database and unrelated
Asterisk or OS configuration are never transplanted. Unknown same-node
configuration or credential fields that require runtime reconciliation block
automatic recovery instead of being silently overwritten.

Prepared restore/migration is a multi-file transaction in an operator-owned
0700 tree, with 0600 files. The validated pre-image journal is durably published
before application writes, individual replacements are atomic, the receipt
is updated, and a failed write rolls back. For an interrupted operation, run:

    python3 scripts/asr-config-export.py --recover-prepared --prepared-target /private/prepared

Recovery refuses a target that was independently modified after the transaction.
A completed transaction is not rolled back during cleanup. Interrupted cleanup
may leave a private .asr-recovery-building-* or .asr-recovery-finished-* directory;
inspect and dispose of it on protected storage. Prepared data and journal
pre-images contain plaintext sensitive information. Keep the tree on encrypted
storage; re-encrypt the reviewed candidate with the local backup utility when
appropriate. This workflow changes the offline candidate only, not installed
services. It is not yet a full live bridge installation or migration mechanism.

## Limited display recovery (development only)

The same-version, same-node display recovery supports only headerTitle,
maintainFriendlyNames and lowPowerMode. It leaves credentials, bridge runtime
configuration, access policy, node assignments and unrelated settings untouched.
Use a disposable fixture to qualify this operation before considering live use.

    python3 scripts/asr-config-export.py --source /private/fixture/config --preview-display /private/path/backup.tar.gz --version VERSION

The output contains the changed field names and a confirmation digest. The
confirmed --restore-display operation takes that digest via --confirm. A stale
digest is rejected. Before replacing config.json atomically, the implementation
writes a private pre-restore copy in the configuration directory. The original
file remains unchanged if replacement fails. No service restarts are issued.

Directory locking coordinates with cooperating Settings writers only. It is
not a substitute for proving that all privileged and runtime writers cooperate.
Recovery copies require an explicit retention policy.

## Release gates still open

- Independent security review, native and container installed-system HTTPS
  qualification, and verification of crypto dependency installation on supported
  architectures.
- Single coherent snapshot across all independent configuration and Favorites
  writers; the current double-read and directory lock cover cooperating writers
  and detect observed changes but cannot prove universal consistency.
- Full live ownership-aware restoration and migration of existing protocol
  runtimes remains open. Missing Standard, Unified Net, Beacon and authorized
  Zello runtimes can be provisioned one at a time through supported installers,
  but existing runtime mutation and bidirectional audio acceptance are separate gates.
  Existing archives do not contain all separately managed runtime credentials,
  ownership manifests, custom assets, upstream scheduling/account data or
  external service state. Do not install those records by copying raw JSON or
  overwriting unrelated Asterisk settings. Use supported setup/reconciliation,
  with per-protocol dependency, service and audio acceptance.
- Full live Favorites and portable credential restoration (prepared-tree
  transaction is implemented, tested offline).
- Upgrade/rollback qualification of the complete installed feature set,
  independent review, exact-head owner approval and explicit deployment approval.

No production restore or deployment is approved by this document.
