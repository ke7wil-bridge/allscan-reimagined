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

## Settings integration (validation only)

System & Recovery now provides Configuration Backup & Recovery in all five
AllScan compatibility versions. A signed-in administrator can validate an
encrypted .asrb archive over verified HTTPS, using the dedicated upload form.
The result shows version, creation time, bridge count and platform only.
The password is passed to the unprivileged validator through a private pipe;
no passwords are placed in command arguments, URLs or validation results.
The application does not persist the password or archive. Normal PHP upload
temporary-file handling applies; review server request logging before use.
Inspection is limited to 8 MB, subject to PHP upload limits. Concurrent
inspection is refused and a command timeout limits work. Missing dependencies
or unverified HTTPS fail closed. The local CLI remains available for larger
archives and offline recovery. No browser restore, migration or backup export
is enabled yet. Actual native and container HTTPS upload and browser layout
qualification remain pending.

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

- Independent review and installed-system qualification of authenticated encrypted
  backups; consistent snapshots across all relevant writers and all files,
  including selected Favorites (#408); offline recovery is implemented, but live
  Favorites restoration and upgrade qualification are pending.
- Full ownership-aware bridge recovery, transactional multi-file restore with
  interrupted-operation recovery, and actual local dependency and node checks.
- Supported migration and user-reviewed mapping of node-specific settings.
- Administrator Settings controls: read-only encrypted validation implemented;
  backup creation, confirmed restoration, safe migration and actual desktop/mobile
  browser qualification remain open.
- Installed-version verification, native and container qualification, upgrade
  and rollback tests, independent review, and explicit owner approval.

No production restore or deployment is approved by this document.
