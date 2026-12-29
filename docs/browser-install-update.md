# ASR installation, updates, and recovery

This workflow is for the packaged release after sandbox qualification. The first installation uses a terminal once. Subsequent ASR updates and rollback use the browser.

> **ONE-TIME TERMINAL UPDATE REQUIRED:** A node running stock AllScan v1.04
> with ASR Beta 8.1.5.7 or earlier cannot complete the transition to AllScan
> v1.05 through its installed browser updater. Run the verified bootstrap
> command in [Terminal recovery update](#terminal-recovery-update) once and
> complete its prompts. After the node reaches AllScan v1.05 and ASR Beta
> 8.1.5.8, future supported AllScan and ASR upgrades return to the browser.

## First installation

From an interactive terminal on the ASL3 node, run this single command after the release is published:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh
```

The bootstrap reads published releases from the fixed ASR GitHub repository. It downloads the matching archive and `.sha256` release asset, verifies SHA-256, rejects unsafe archive members, then starts `install.sh`. Follow the installer's prompts for node identity, the stock AllScan backend, and ASR setup. If the official AllScan installer is required, its own prompts remain interactive; the bootstrap does not bypass them.

On a host where `/var/tmp` is too small or mounted `noexec`, use an existing
writable, executable directory on another filesystem:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo env ASR_STAGE_DIR=/opt/asr-temp TMPDIR=/opt/asr-temp bash /tmp/asr-bootstrap.sh
```

The selected directory is used consistently by bootstrap, installer preflight,
subprocesses, and official AllScan staging. `ASR_STAGE_DIR` takes priority over
the standard `TMPDIR` variable.

Open `/asr/` after installation and log in with an existing AllScan administrator account. Stock `/allscan/` and ASR `/asr/` share users and data but keep separate browser sessions.

## ASR updates

In ASR, open **Admin → Update ASR**.

Layered Docker deployments use the startup-selected workflow in [Layered Docker browser updates](container-browser-updates.md). `external` mode is notification-only; `container` mode uses the authenticated host broker, versioned images, full persistent-volume backup, automatic rollback, and health checks. The Docker socket is never mounted into the web container.

For the one-time v1.04-to-v1.05 transition on ASR Beta 8.1.5.7 or earlier, use
the terminal command above. After Beta 8.1.5.8 is installed, these browser steps
also handle a future AllScan upgrade when the published ASR release includes an
exact compatibility layer and a pinned, verified upstream AllScan archive.

1. Choose **Check for Update**. ASR reports the current and latest published versions.
2. Choose **Run Preflight**. It checks compatibility with installed stock AllScan, service and configuration readiness, disk space, backup storage, and whether restart or reboot is required.
3. Choose **Install verified update**, then **Confirm update**. ASR queues one root-owned job. You may close the browser while it runs.
4. Return to **Admin → Update ASR** to see progress. ASR reloads itself after a successful health check.

The browser can request only fixed updater operations. The helper selects release assets from the ASR GitHub repository, checks their expected names and URLs, verifies the companion SHA-256 digest, validates archive contents, creates a rollback backup, applies the release, and runs application health checks. It does not install a GitHub branch, user-provided URL, path, shell command, or service name.

For a supported stock AllScan change, the target ASR release declares the exact
upstream version, commit, URL, and SHA-256 checksum. The updater verifies and
stages that release before changing files, preserves the node's `.ini` files,
and backs up stock AllScan and ASR together. A failed installation or health
check restores the matching pair. ASR never installs an unpinned upstream
branch or an AllScan version without a packaged compatibility layer.

### Terminal recovery update

If the browser updater cannot start, run this once from an interactive terminal
on the node:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh
```

The bootstrap still downloads the published archive and checksum, verifies
them, creates the normal rollback backup, and runs the supported installer. It
does not replace preserved AllScan accounts, Favorites, node configuration,
ASR settings, branding, or bridge configuration.

## Backups and recovery

Open **Admin → Settings → System & Recovery → Roll Back ASR Version** to review available versions. Choose the previous version, select **Roll Back to Selected Version**, review and confirm. Keep the page open until **Rollback Completed** appears, then select **OK** to return to the dashboard. On Docker nodes the same page offers the one version saved by the last browser update (the Update ASR dialog's **Roll Back…** does the same), and says in plain words when going back is not possible. Ordinary Settings **Save** does not start a rollback.

If an ASR update fails during apply or health checks, the updater attempts to restore the previous known-good installation and checks its served page. The Update ASR dialog reports whether recovery succeeded. If a restart interrupted a job, use **Check for Interrupted Update** under Settings → System & Recovery, or the recovery control in the Update ASR dialog. Recovery refuses to act while the update service is still running. If it requests manual review, do not retry or clear recovery state until the original installation is healthy.

The release installer retains the newest ten rollback backups by default. Browser status shows human-readable steps and sanitized results. Root-owned job logs contain the installer details and are not returned through the update API.

### Favorites backup downloads and Chrome security warnings

In the ASR Favorites module, select the intended Favorites File and choose **Download file**. The attachment is the selected original INI file, not a full configuration backup; separate Favorites appearance/order metadata is not included in that attachment. Keep a full supported node backup as well when migrating or upgrading.

If Chrome reports an unverified, insecure or blocked download, stop and check the exact warning and the dashboard address. Use the node's correct HTTPS hostname with a valid certificate trusted by the browser. A local CA can be appropriate for a private node when the administrator verifies its identity and provisions trust through the normal managed certificate process. Do not bypass certificate errors, turn off Safe Browsing, add broad download exceptions, or switch to HTTP to force a download. A trusted certificate does not guarantee that Chrome will accept an INI attachment. In controlled Windows Chrome testing, identical content served over trusted HTTPS was blocked when named `.ini` but downloaded when named `.txt`; a self-signed endpoint was rejected before either download could begin. These are separate security checks, and browser outcomes can vary by version, profile and policy. ASR retains the original INI filename and does not rename files to avoid browser protections. If a trusted HTTPS connection still produces a warning, use the terminal backup procedure below and report the Chrome version, operating system, exact warning and filename extension; do not share credentials or private Favorites contents.

If a trusted browser download is unavailable, use an authenticated terminal or SSH/SFTP session with a verified host key and an account authorized to read the original file. **View file** in the Favorites module shows the selected source path and content; the terminal copy is preferable to copying text from that view because it preserves the original bytes and line endings.

For the default canonical list, on the node:

```bash
umask 077
backup=$(mktemp "$HOME/favorites-backup-XXXXXXXX.ini") &&
  sudo cat /etc/allscan/favorites.ini > "$backup" &&
  sudo sha256sum /etc/allscan/favorites.ini &&
  sha256sum "$backup"
```

If any command fails or the hashes differ, discard that backup and investigate before retrying. Compare the two SHA-256 values before transferring the backup over trusted SSH/SFTP. For a different selected list, confirm its exact source path first and use that path in both source commands. Keep backups private. To restore or import, use the supported Favorites management/recovery workflow, review the selected target and keep a backup of the current file before applying changes. A compatible import preview merges new entries rather than silently replacing existing customizations.

## Configuration and user state

Use **Admin → Settings** for routine ASR configuration. The current category has its own Save button. Guided bridge installation, updates, rollback and scheduled actions have separate controls and confirmations. AllStar node configuration and stock AllScan settings remain in their existing locations. The updater retains ASR configuration, Favorites and metadata, Custom Commands, scanning and bridge settings, branding, uploaded content, TGIF persistent state, and other user-owned paths according to the [preservation inventory](browser-updater-state-inventory.md). Browser-only dashboard preferences stay in the browser profile.

An isolated sandbox preserved the contents of 21 sampled user files through an update, forced failure, and queued rollback. A metadata-rich Favorites fixture also retained its description, order, and color through reapply. Browser-local preferences, visual rendering, and live radio operation still need targeted checks before publication.

## Release model and troubleshooting

`package.json` is the build version source. Packaged API version metadata must match it. `install.sh` reads the packaged manifest; the release checker reads the installed master. Each published archive must be named `allscan-reimagined-<version>.tar.gz` and have a matching `.sha256` asset under the same GitHub release tag.

If the update dialog says no update is available, check again after a release is published. If preflight fails, its reason is shown before any installation starts. If recovery needs attention, first review the available browser rollback backups; do not retry an update until the prior installation is healthy.

## Optional QSO One Beacon bridge

See the [Beacon operator guide](beacon-operator-guide.md) for installation, adoption, dashboard controls and ownership-aware lifecycle.
