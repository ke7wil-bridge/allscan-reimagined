# ASR configuration recovery — staged implementation (#127)

## Current scope

The existing version-1 local configuration export remains compatible.
It contains config.json and, when present, secrets.json and station-map-cache.json.
Archives are mode 0600 but **not encrypted**. Keep them on trusted encrypted
storage, never in a web directory, issue attachment, email, or diagnostic bundle.
Archive checksums detect corruption, not authenticity. Use only trusted backups.

The command below validates an archive without extracting any files:

    python3 scripts/asr-config-export.py --inspect /private/path/backup.tar.gz

A read-only comparison additionally checks the target ASR version, platform and
node layout:

    python3 scripts/asr-config-export.py --preview /private/path/backup.tar.gz --version VERSION

VERSION must be the actual installed version; the current preview does not
independently verify it. The preview is not clearance to restore all settings.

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

- Authenticated, encrypted credential backup; consistent snapshots across all
  relevant writers and all files, including selected Favorites (#408).
- Full ownership-aware bridge recovery, transactional multi-file restore with
  interrupted-operation recovery, and actual local dependency and node checks.
- Supported migration and user-reviewed mapping of node-specific settings.
- Administrator Settings controls with authorization, CSRF, confirmation,
  safe staging, and desktop/mobile browser tests.
- Installed-version verification, native and container qualification, upgrade
  and rollback tests, independent review, and explicit owner approval.

No production restore or deployment is approved by this document.
