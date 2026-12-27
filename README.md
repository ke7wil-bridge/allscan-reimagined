# AllScan Reimagined

AllScan Reimagined is a configurable interface and security layer for David
Gleason's AllScan. RC.1 carries compatibility overlays for AllScan
v1.02–v1.10 and v1.14, uses the official backend at `/allscan/`, and installs the
Reimagined interface separately at `/asr/`. The exact installed AllScan
version must have its matching overlay; v1.07–v1.14 remain release-candidate
scope pending final exact-head qualification.
The two interfaces share the node's existing AllScan accounts and data without
copying credentials between nodes.

AllScan Reimagined is customized by KE7WIL.

If you're using AllScan Reimagined, I'd appreciate a quick email letting me know you're running it. It helps me understand how ASR is being used and support its continued development. [Email KE7WIL](mailto:ke7wil@gmail.com).

This archive is **RC.1.1**. It adds ASR Assist (optional, off by default; see `docs/asr-assist-guide.md`) and Docker rollback from the browser to RC.1, the first release candidate for 1.0 (Beta 8.9.7 was the last beta). It builds on Beta 8.9.7, a maintenance update that removes BrandMeister from DMR networks (BrandMeister does not allow bridging), lets EchoLink and D-Star be set up on Docker installs, adds D-Star bridges with a USB AMBE stick and fixes Net Bridge, P25 and YSF connect and disconnect. It keeps Beta 8.9.6's multiple DMR networks, optional passkey sign-in and signed release checksums, and preserves the complete Beta 8.9 series with version-labeled cumulative release notes. RC.1.1's changes are in `release-notes/v1.0.0-rc.1.1.md`. Publication requires qualification and approval.

Beta 8.5 improves installer recovery, Favorites management, Support and
Feedback, read-only diagnostics, and release-note accessibility. It preserves
the published Beta 8.4.3 bridge configuration, services, transports, and APIs.

Beta 8.1.5.7 fixes native installation on nodes whose web server uses a
nonstandard port, prevents a harmless unloaded DMR worker from rolling back a
Net Bridge mode switch, remembers the selected Node Control action and Permanent
option, and corrects Favorite-description and bridge-form display issues.
Beta 8.1.5.6 fixes native browser updates, validates the exact packaged archive,
lets operators dismiss the current update reminder until the next release, and
extends stale-tab cache protection to layered Docker installs.
Beta 8.1.5.5 adds persistent Net Bridge mode-switch errors, accurately labels
unselected bridge services as intentionally inactive, and detects restored browser
tabs whose JavaScript no longer matches the node's installed version. Beta 8.1.5.4
installs and continuously repairs the missing systemd worker used
to start browser updates. It retains the Beta 8.1.5.3 DMR and digital-bridge
Talkers-card repair and the AllScan v1.04 compatibility and reliability work
from previous releases.

Native Zello setup requires an [authorized external runtime](docs/development/issue-376-zello-external-runtime.md); ASR does not redistribute it.

## What's New in Beta 8.1

- Connection Status can now recover safely from a transient Asterisk Manager
  XStat/SawStat timeout without requiring an Asterisk or node restart. Recovery
  waits through a cooldown, backs off failed recovery attempts, and requires
  three consecutive successful bounded probes before normal polling resumes.
- The circuit breaker still fails closed and continues showing the last
  confirmed connection state while Asterisk remains unhealthy.

## What's New in Beta 8

- Connection Status now uses bounded Asterisk Manager reads and a per-node
  circuit breaker, so one unhealthy AMI request cannot indefinitely stall or
  erase otherwise healthy node status.
- Beta 8 development adds the bridge-management and dashboard work on top of
  the Beta 7.5 public baseline.
- Existing manual/shared bridges remain external and untouched. ASR-managed
  bridges retain immutable ownership recorded at creation, with
  retire/recreate required for managed mode or role changes.

[Read the Beta 8.1 release notes](release-notes/v1.0.0-beta.8.1.md).

> **ONE-TIME TERMINAL UPDATE REQUIRED:** If the node is running stock AllScan
> v1.04 with ASR Beta 8.1.5.7 or earlier, the browser updater cannot complete
> the transition to AllScan v1.05. Run the verified command below once and
> complete its prompts. After the node reaches AllScan v1.05 and ASR Beta
> 8.1.5.8, future supported AllScan and ASR upgrades return to
> **Admin → Update ASR** in the browser.

## Install

For a fresh installation, run this one-time command from an
interactive terminal on the ASL3 node:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh
```

The bootstrap downloads a published ASR archive, verifies its companion
SHA-256 asset, and starts the installer. Complete its prompts, including those
from the official AllScan installer if stock AllScan needs an update. After
installation, use the browser for routine ASR updates and recovery. See the
[browser installation and update guide](docs/browser-install-update.md).

If `/var/tmp` is too small or mounted `noexec`, select an existing writable,
executable directory on another filesystem. For example:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo env ASR_STAGE_DIR=/opt/asr-temp TMPDIR=/opt/asr-temp bash /tmp/asr-bootstrap.sh
```

The bootstrap, resource preflight, subprocesses, and official AllScan staging
all use that directory. `ASR_STAGE_DIR` takes priority over `TMPDIR`.

## Update an existing installation

For a normal update to a newer published ASR version, open `/asr/`, then choose
**Admin → Update ASR → Check for Update** and follow the preflight and
confirmation steps.

If the node is running stock AllScan v1.04 with ASR Beta 8.1.5.7 or earlier,
or if the browser updater cannot start, run this verified terminal command:

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh
```

Complete the installer prompts. Once the node reports AllScan v1.05 and ASR
Beta 8.1.5.8, use the browser for future supported AllScan and ASR upgrades.
ASR stages a release-pinned, checksum-verified AllScan tree and backs up both
applications before changing either one. This command is also the supported
recovery path when the browser updater cannot start. The installer creates a
rollback backup and preserves the existing AllScan
accounts, Favorites, node configuration, ASR settings, branding, and bridge
configuration. Do not copy files from a Git checkout into the live web root.

## Setup Prompts

The installer explains and configures the two web interfaces:

```text
/allscan/  Original stock AllScan
/asr/      AllScan Reimagined
```

They share users, Favorites, the database, and node settings, but each path
keeps its own browser login session. The installer also explains that enabling
the optional stock `/allscan/` login requirement blocks unauthenticated
read-only dashboard monitoring as well as control.

The installer detects the node number, callsign, and known bridge services.

It asks for:

```text
Header title
Optional PNG/JPEG/WebP logo path
Bridge card node numbers when bridge services are detected
```

The browser tab title is set automatically from the header title:

```text
Header title | ASR
```

Press Enter/Return at the logo prompt to use the default ASR logo. After
installation, **Admin → Reimagined Settings** can change the header title,
upload a PNG, JPEG, or WebP header logo under 8 MB (the browser shrinks big images), configure up to one hundred
bridge cards and optional client sources, maintain friendly bridge names, save
QRZ XML credentials, opt Standard Bridges into fixed-link recovery, import a
validated YSF reflector list, add persistent custom YSF reflectors, control whether ASR login is required, and roll back to
one of the five newest valid previous ASR versions.

**ASR Assist** is an optional helper that is off by default; see [docs/asr-assist-guide.md](docs/asr-assist-guide.md).

**Admin → Help & Instructions** explains the dashboard, Favorites, bridge
cards, isolated DMR/YSF/P25/NXDN/M17 Net Bridge controls, Lookup and the station map, update notices,
rollback, diagnostics, and hard-refresh behavior.

P25 and NXDN controls require a separately provisioned bridge stack with
authenticated local MQTT, per-instance topic permissions, and matching
root-only controller credentials. ASR fails closed when that boundary is absent.

The Reimagined credit remains:

```text
by KE7WIL
customized by KE7WIL
```

Only the top header logo is customizable. The footer always uses the ASR logo.

If bridge services are detected, the installer reviews the bridge card node numbers before saving them. Press Enter/Return to accept a detected node number, type a corrected node number, or type `none` to hide that bridge card.

## Updates

Open **Admin → Update ASR** in `/asr/`. Check for a release, run preflight,
then confirm installation. The root-owned updater verifies the release and
checksum, creates a rollback backup, runs the existing installer, checks the
served application, and restores the previous version on failure. No update
starts automatically. The latest ten rollback backups are retained by default.

For a corrected rebuild with the same displayed version, use the one-line
terminal command under [Update an existing installation](#update-an-existing-installation).
The browser updater compares version numbers and may not offer a same-version
package again.

For rollback or interrupted-update recovery, open **Settings → System & Recovery**.
A stopped, interrupted update can also be checked from the Update ASR dialog.
See the [full browser workflow](docs/browser-install-update.md).

## Personal Configuration

Node-specific settings are stored outside the web root:

```text
/etc/allscan-reimagined/config.json
```

Nodes that must reconnect automatically can be placed in the optional
`requiredAllStarLinks` list. ASR uses structured app_rpt commands and bounded
30-second, 60-second, then five-minute retry backoff; do not also place those
nodes in `startup_macro`.

```json
"requiredAllStarLinks": ["578990"]
```

Uploaded logos are stored in:

```text
/var/lib/allscan-reimagined/
```

For routine ASR configuration, use **Admin → Settings** in
the browser. Browser-only dashboard preferences remain in the browser profile.

### Smaller-node performance

The Access section includes **Low-Power Node Mode** for adaptive node-side Asterisk polling on resource-constrained hosts. Viewer performance is separate: **Menu → Theme → Reduce browser activity** stores a preference only in that browser, uses static animated-theme backgrounds, and slows that viewer's bridge and temperature refreshes. The admin-only **Performance Stats** page shows load, temperature, memory, disk use, request activity, active viewers, and ASR timer state without reloading the page.

## Accounts and Secrets

AllScan's account database remains local to each node at:

```text
/etc/allscan/allscan.db
```

It is never included in this repository or an installation package. No AMI password, API token, login, private key, or node-specific credential belongs in this repository.

## Building a Release

```bash
pnpm install
./build-release.sh
```

The release archive and SHA-256 checksum are written under:

```text
release/
```

## Layered Install

The installer keeps stock AllScan at `/allscan/` and ASR at `/asr/`. If the stock backend needs installation or upgrading, the first installer invokes the upstream AllScan installer interactively. Later browser updates stop at preflight when a stock backend upgrade is required.

The repository itself does not vendor the full upstream AllScan source tree. The compat snapshot under `compat/allscan-v1.02/` contains the files needed for the overlay layer.

## Docker Layered Stack

This repository now includes a Docker stack that pulls stock AllScan from the upstream GitHub repository at runtime and then layers AllScan Reimagined into `/asr/` while keeping stock AllScan at `/allscan/`.

1. Copy `.env.example` to `.env` and set your AMI credentials (`ASR_AMI_PASS`) plus node values.
2. Ensure your ASL3 container is running on the `asl3-docker_default` network.
3. Build and run:

```bash
docker compose up --build
```

4. Open:
  - `http://localhost:4173/allscan/` (stock AllScan)
  - `http://localhost:4173/asr/` (AllScan Reimagined overlay)

## Documentation

- [Browser installation, updates, backups, and recovery](docs/browser-install-update.md)
- [Updater user-state preservation inventory](docs/browser-updater-state-inventory.md)
- [Lookup page and station origin map](docs/lookup-map.md)
- [Beta 8.1 release notes](release-notes/v1.0.0-beta.8.1.md)
- [Beta 8 release notes](release-notes/v1.0.0-beta.8.md)
- [Beta 7.5 release notes](release-notes/v1.0.0-beta.7.5.md)
- [Beta 7.3 release notes](https://github.com/ke7wil-bridge/allscan-reimagined/blob/main/release-notes/v1.0.0-beta.7.3.md)
- [Beta 7.1 release notes](https://github.com/ke7wil-bridge/allscan-reimagined/blob/main/release-notes/v1.0.0-beta.7.1.md)
- [Beta 7 release notes](https://github.com/ke7wil-bridge/allscan-reimagined/blob/main/release-notes/v1.0.0-beta.7.md)

## Original AllScan

AllScan Reimagined is based on AllScan by David Gleason, NR9V.

Original AllScan source:

https://github.com/davidgsd/AllScan

See [ATTRIBUTION.md](ATTRIBUTION.md) for more detail.
