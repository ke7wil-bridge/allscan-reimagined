# Layered Docker browser updates

Beta 8.7 supports three startup-selected update modes:

- `native` keeps the traditional host updater behavior. This remains the default when the variable is unset.
- `external` checks releases and shows installed/latest versions, but the UI offers no install action and the API rejects update, preflight, and recovery requests.
- `container` enables authenticated browser updates through the existing host broker.

The supported Compose service declares both variables explicitly:

```yaml
image: ${ASR_IMAGE:-allscan-reimagined:local}
environment:
  ASR_UPDATE_MODE: ${ASR_UPDATE_MODE:-external}
```

Set `ASR_UPDATE_MODE=container` only for a deployment using the supported host broker. Startup rejects unknown values. The setting survives restarts through Compose/environment state; startup and release checks do not edit tracked source. The entrypoint also records the selected mode in a root-owned runtime file outside the persistent web and configuration volumes. Settings reapply uses that record even when sudo clears the environment. A missing, unsafe, or conflicting record blocks reapply rather than deleting the updater; restart the correctly configured ASR web container to recreate the startup record. The #316-capable layered image can start before the host broker socket exists: it installs only the narrow host clients for delegated operations, leaves read-only host status mounts unchanged, and rejects host control/update requests until the authorized broker is available. A missing socket does not grant a local substitute for delegated controls.

On a clean deployment, supply the authoritative ASL node-database directory, all four writable persistent volumes, and the read-only runtime/socket directory mounts. Start the isolated web and Asterisk services, run the verified host installer below, then validate the broker and approve the Compose configuration from the host. Do not make host runtime directories writable to solve startup ordering. Older images without the cold-start correction may require a staged first startup without the host status mounts, followed by host installation and recreation using the final read-only mounts.

## Security boundary

The browser API requires an authenticated AllScan administrator. State-changing calls also require POST, same-origin validation, and the fixed `X-ASR-Requested-With` header. The container client can submit only six fixed operations to `/run/allscan-reimagined-host/bridge-setup.sock`. The root broker validates the Unix peer UID against its root-owned profile and runs only the installed updater. Neither the web container nor PHP receives `/var/run/docker.sock`, a shell command, image name, URL, path, Compose service, or release version from the browser.

The host updater accepts only the fixed GitHub release assets already enforced by the native updater. It verifies the companion SHA-256, validates the archive, requires a packaged container Dockerfile, and derives the Compose project/service/config files from Docker labels on the uniquely configured ASR container.

### Host files that come with an update

The browser update installs every host helper the new release lists (the host broker, the bridge setup, renumber and endpoint-inventory helpers, and so on), publishes the broker last, and checks each file before it finishes. A Docker node updated this way needs no separate host install for new features such as bridge renumbering or the endpoint inventory.

A node that was hand-built, or updated another way (for example a private image that cannot use the browser update), needs an administrator to run the host install once first. Until then those features are unavailable: Bridge diagnostics shows the endpoint inventory as "unavailable" (never "no conflicts"), and a bridge number change cannot be made (the page shows an error and nothing is changed).

### Administrator-only private candidates

A reviewed private candidate can be installed only through the host command line. It is never accepted from the browser, broker protocol, a URL, or an image name supplied by PHP. The administrator must authorize the exact archive digest, packaged version, local image tag, and immutable image ID. The updater copies the archive into its root-owned cache, validates it with the normal release stager, and rechecks both archive and image identity in the worker before downtime.

The private workflow is deliberately separate from a public release update:

1. Run `bootstrap-private-host` from the reviewed checkout stacked on the approved candidate. This creates a complete host-helper rollback backup and installs the recovery-aware worker without stopping the web container, Asterisk, bridges, or EchoLink authority.
2. Run `queue-private` through the installed root helper with the archive path, SHA-256, packaged version, image tag, image ID, and the same SHA-256 again as the explicit authorization value.
3. Record the returned job ID and follow it through the normal status/diagnostic interface.

The workflow is accepted only when the running 641890 EchoLink authority is active, boot-disabled, has both trusted opt-in markers, and is byte-identical to the candidate package. Before web-container downtime it writes a durable transaction, stops the authority cleanly, and verifies that its package and markers did not change. It then uses the existing four-volume backup, host-helper backup, immutable previous-image record, Compose replacement, and health checks. The authority is restarted only after the candidate serves the expected version and publishes a fresh identity feed. Any handled failure restores the previous image, volumes, helpers, and authority. Boot recovery uses the same transaction and restores the authority after restoring the previous web container. A changed service package, marker, archive, workflow, image, Compose model, or restart policy fails closed.

Keep both the workflow-bootstrap backup and the update job backup until live protocol acceptance is complete. This path does not publish a release, merge a branch, enable the EchoLink unit at boot, activate idle disconnection, or authorize a different node.

## Packaged stock AllScan

Both the source-tree development image and the staged release image package the exact
AllScan commit in `stock-allscan.json` at image-build time. The shared packager validates
the manifest, checks out the immutable commit, verifies the Git object graph and confirms
the upstream version before either Dockerfile sets `ASR_PACKAGED_ALLSCAN=1`. At startup,
the entrypoint rejects a packaged image whose `/opt/upstream-allscan` commit does not match
the manifest; it never fetches the upstream repository in packaged mode. Network access is
therefore required while building the image, not while initializing fresh or restored
persistent volumes.

`python3 scripts/asr-packaged-allscan-self-test.py` is part of the release gate and checks
both Docker build paths and the entrypoint contract. After building a uniquely tagged QA
image, run the opt-in real-image gate with
`python3 scripts/asr-packaged-allscan-self-test.py --image <qa-tag>`. It uses no network,
publishes no ports, applies CPU/memory/PID limits, creates disposable volumes, checks HTTP,
SQLite, PHP and JSON, then recreates the container to verify persisted data. Never point
this test at production volumes or replace a production image tag.

## Update sequence

1. **Check for Update** reads release metadata without changing the host.
2. **Update Now** queues one root-owned systemd job.
3. The host downloads and verifies the release, then builds `allscan-reimagined:<exact-version>` before downtime.
4. The updater durably records the original image identity and approved Compose snapshot before stopping the ASR web container. The updater archives the complete writable mounts at `/var/www/html`, `/etc/allscan`, `/etc/allscan-reimagined`, and `/var/lib/allscan-reimagined` under `/var/backups/allscan-reimagined-container/<job-id>/`.
5. On a host with the #316-capable updater installed, the worker also snapshots the release-managed host Python helpers, including files that do not yet exist. It verifies the backup hashes, installs the helpers from the verified release, and verifies the installed bytes and modes before starting the new web service.
6. Compose recreates only the ASR web service with the new image. Persistent volumes, networks, ports, environment, node identity, and host bridge/Asterisk runtimes remain attached.
7. Health checks require the expected version and a served `/asr/` page. A failed replacement restores the previous host helper set and volume archives, recreates the previous image, and verifies the restored page.

The update notice clears after the replacement reports the installed release version on the next check. No update runs without an administrator choosing **Update Now**.

## One-time host bootstrap

Use a locally verified release archive containing the #316-capable host updater and worker unit. Do not substitute a branch checkout or unverified download. Hosts running the original Beta 8.7/8.7.1 updater cannot bootstrap this capability through a browser update alone: the old worker neither installs host helper updates nor has the required systemd write paths. An authorized administrator must perform the one-time migration **before** the next browser upgrade. Subsequent supported releases can migrate their managed Python helper inventories automatically. Changes to systemd units, tmpfiles, host packages, or other host infrastructure still require an explicitly reviewed migration path; do not assume that copying a new installer updates those resources. The release installer declares `HOST_UPDATER_INFRASTRUCTURE_SCHEMA`; an incompatible or absent schema is rejected before stopping the web container. Increment this contract when changing the updater infrastructure and qualify the migration separately.

From the extracted archive, an administrator runs:

```bash
sudo python3 payload/scripts/asr-container-host-install.py install \
  --web-container <current-asr-web-container> \
  --asterisk-container allstarlink3 \
  --preserve-bridge-runtime
```

For an already-running radio node, use `--preserve-bridge-runtime` to install the updater boundary without restarting managed bridge services. The provisioning and Asterisk broker sockets and recovery timer are still installed/reloaded; bridge processes are not explicitly restarted.

Before that command, update the deployment's Compose service to the `ASR_IMAGE`/`ASR_UPDATE_MODE` form above and set `ASR_UPDATE_MODE=container` in its protected host `.env`. The installer records the exact web and Asterisk container identities, persistent mount roots, and authorized web UID in `/etc/allscan-reimagined/container-provisioning.json`; installs the broker/updater and root worker unit; and restarts the broker socket. This is a host mutation and requires a fresh backup, rollback plan, and action-time approval.

### Live status and the host broker

The host broker accepts a few requests at a time (`MaxConnections` in the socket unit). Anything the page polls must not go through it. The `allscan-reimagined-standard-dmr-activity.service` host publisher writes bridge activity and, when Zello is installed, `zello-dashboard.json` into `/run/allscan-reimagined-bridge-control`, and the web container reads those files. The API asks the broker for the Zello snapshot only when the host has not published that file.

If a bridge service status can't be read, the card keeps its last known result for 60 seconds. After that it shows a warning without a Repair button. Only a proven fault, such as a stopped service, shows OFFLINE and Repair Bridge. Recent Zello talkers stay listed when a sample is late; live state needs a sample less than 1 second old.

### Schema 2: legacy Last Talker migration (qualification candidate)

Before the first upgrade that introduces durable Last Talker history, the host must already run the verified schema-2 updater. Schema-1 workers reject the schema-2 archive before downtime; a browser upgrade alone cannot install this prerequisite. Use the verified archive's administrator bootstrap path with a reviewed backup and inactive manual EchoLink authority service. The host must have an explicitly configured `ASR_NODE_NUMBER` and an unmounted `/run/allscan-reimagined` in the original web container; alternate runtime mounts require separate administrator migration.

The schema-2 worker stops the original web container, reads its exact node-scoped legacy history from the stopped writable layer, validates the bounded single-file archive, and writes the original bytes to the persistent ASR state volume before the rollback snapshot and replacement. It refuses malformed input, unsafe paths or ownership, unknown Docker errors, and conflicting existing durable history. Current Talker state is never imported. A failure before the backup-ready transaction restarts the original container. A rollback image predating the durable history reader may retain the migrated file without displaying it; actual legacy-upgrade, rollback visibility, and host-bootstrap acceptance remain required before release.

## Going back to the previous version (rollback)

**Update ASR → Go back to the previous version → Roll Back…** returns a Docker node to the version it ran before its last browser update. It needs no password and no terminal: the browser calls the fixed `allscan-reimagined-updater --rollback` sudo entry, which queues a root worker just like an update.

- After every successful update the updater keeps the previous image tagged `allscan-reimagined-rollback:<job-id>` (newest only) so `docker image prune` cannot remove it. The pre-update backup under `/var/backups/allscan-reimagined-container/<job-id>/` is never pruned by ASR.
- The check (`update-check`) reports `rollback.available` only when the installed version is still the one that update installed, the backup and its transaction record verify, and the previous image is still on the node. Otherwise it gives a plain-language reason. The update that first installs this feature cannot be rolled back through it (the older updater did not tag the image); a later update can.
- A rollback first takes a safety backup of the current state and records a transaction, then restores the pre-update backup (volumes, host helpers, previous image). Settings changed since the update are set back; the safety backup keeps a copy. A failed or interrupted rollback is put back by the same recovery used for failed updates.
- **EchoLink / maintenance-coordinator nodes (641890):** rollback is offered only when that update recorded a verified public-authority restore point and the EchoLink producer files are unchanged since. It follows the same reviewed sequence as an update: radio-idle check, maintenance-coordinator admission when the node is enrolled, hold + producer stop + consumer pause, safety backup, restore, then the EchoLink producer is re-armed and a fresh identity feed is required before the job is marked complete. A failure or reboot mid-way is recovered by the normal recovery from the rollback job's own transaction. It works with or without maintenance-coordinator enrollment (without it the worker runs directly, like the update). Only an update made by a public-authority release creates this restore point; a node whose last update used the older private-candidate EchoLink snapshot is refused with a plain message until its next public update. Exercised end to end on a 641890 look-alike (test node 641897: real producer, unit, markers, interlock, coordinator; release signed with a test key; Asterisk activity and the ASTAPI snapshot relayed from the test node): coordinated update, rollback from the browser and from the container's sudo entry, radio-busy refusal, a failure after the producer was stopped, and a worker killed mid-restore; then again unenrolled like 641890 (no coordinator state, no enrollment marker): direct update, both rollback entries, radio-busy refusal, and a worker killed mid-restore recovered by `recover-interrupted` without the coordinator. Still needs one live 641890 run before release.

## Recovery and rollback

Handled update failures roll back automatically. Keep the job ID shown by the browser; its root-only backup directory contains `manifest.json`, one archive per persistent volume, and (for the #316-capable updater) `host-helpers/manifest.json` with the original file contents, permissions, checksums, and absent-file records. Do not delete that directory until bridge and dashboard acceptance are complete. The #316 worker writes a durable phase record before downtime and marks the backup ready before changing any helper. The installed recovery service runs on worker failure and at host boot; it restores the original verified helper set, volume archives, and immutable image if an interrupted transaction reached the backup-ready phase. Earlier interruptions restart the unchanged original container or clear a job that never reached downtime. A corrupt or legacy ambiguous transaction fails closed and blocks new updates. Browser recovery requests launch the same fixed root worker rather than modifying privileged files inside the broker's sandbox.

The supported restart policies are `no` and `unless-stopped` (a manually stopped container must remain stopped during an interrupted host migration). The worker rejects `always` and other policies before downtime. An installed recovery service can be invoked by an administrator with `sudo systemctl start allscan-reimagined-container-update-recovery.service`. Review the original job status and journal if the recovery service fails; do not clear the state simply to enable another update.

For an authorized isolated host with no network path, the root-only host installer accepts `--m17-catalog-file` together with `--m17-catalog-sha256`. The file must be an absolute, root-owned, mode-0600 regular file with one link; its exact raw SHA-256 and the ordinary official M17 schema validator must both pass. Omitting these options retains the authenticated HTTPS download path. Never substitute a generated catalog, relax ownership, or omit the digest.

If automatic rollback reports manual intervention, stop the ASR web service and restore only through the installed host updater or a reviewed recovery procedure using that exact manifest. Never unpack a backup over a running container, never restore one node's backup to another node, and do not alter the Asterisk or bridge host configuration as part of web-container recovery.

For planned rollback testing, use a disposable candidate/version pair or an approved non-critical node. Confirm afterward:

- installed ASR version and `/asr/` health;
- all four volume sentinels/configuration hashes;
- node number, Favorites, users, uploaded assets, and ASR settings;
- Standard and Net Bridge configuration, service health, and exclusive USRP ownership;
- no Asterisk container recreation and no retired URF runtime.


## Cold-start smoke test

Development hosts with Docker and a locally built image for the checkout's version (`allscan-reimagined:<package.json version>`, or set `ASR_QA_IMAGE`) can run `python3 scripts/asr-container-cold-start-docker-self-test.py`. The test mounts the checkout's layered entrypoint, reapply script and helper scripts over that image and uses fresh disposable volumes, read-only runtime directories, an offline node-database fixture and an isolated network namespace. It checks that startup succeeds, mount permissions/content remain unchanged, a missing broker fails closed, and a late fixed read-only protocol responder can be reached without recreating the web container. For exact-release qualification, build the checksum-verified archive staged through `asr-updater.py`'s normal `stage_release` routine and pass `--packaged-image <local-QA-image-tag>` to exercise the packaged entrypoint and reapply script without replacing them. Use an isolated QA image tag; do not replace the live node's image tag. Add `--browser` (with Playwright installed) for the real AllScan administrator login, anonymous and cross-origin rejection, update dialog, and one authenticated Update Now request. The fixed protocol fixture deliberately refuses host mutations. No production service or Docker socket is exposed to the test container. These are not substitutes for the full clean host installer or an authenticated browser upgrade with a real root broker.

### Private-candidate qualification HOLD: EchoLink consumer authority

The Dec 11 installed #508/#509 qualification exposed a volatile consumer opt-in marker in the ASR web container's writable layer. Recreating either the candidate or previous image lost that marker. The previous image and radio runtimes recovered, but the authority producer failed closed and disarmed. This is a release-readiness blocker, not an accepted deployment.

The follow-up guard rejects private updates before downtime unless the exact dedicated consumer authorization is preserved by a matching approved read-only directory bind and trusted host path. The only accepted source is the root-owned, non-group/other-writable directory `/etc/asr-talker-authority-641890-consumer`; it must contain the trusted `echolink-session-authority-enabled` marker and may also contain the separately authorized `m17-ingress-authority-enabled` marker. No producer, managed-logging, external-M17, or other authority flag is accepted. The approved Compose model and live container must bind that directory read-only onto `/etc/asr-talker-authority`, with no nested mount that could replace the directory or either marker. Any other entry fails closed. The updater snapshots the exact marker set and hashes, then rechecks the model, live mount, source directory, and unchanged authorization under the maintenance locks and after candidate recreation or rollback. It never creates either marker. It validates EchoLink identity feed schema, node, generation boundary and freshness, and does not allow a still-running producer to race web rollback. Failed authority remains an explicit administrator recovery case; public updates keep the existing manual-service and residual-marker refusal.

The directory bind is a proposed contract, not an installed migration or permission to activate authority. A single-file bind is prohibited because unlinking its host source leaves the mounted inode authorized. With the dedicated directory bind, removing the marker on the host is visible immediately in the running container; adding it again is a new explicit authorization and must never be performed by the updater, recovery service, installer, or container. Before removal, stop and disable the producer, confirm no private update or recovery transaction is pending, remove the consumer marker, verify it is absent inside the container and the feed is invalid, then remove the managed-logging and producer markers. Restore global module debug and the dedicated logger to the pre-service state before invoking the inactive-only service remover. The remover may delete only its unchanged recorded inventory; retain the dedicated directory, updater backups, transaction records, and previous image until acceptance and rollback review are complete.

Authorization lifecycle acceptance requires all of the following on the exact reviewed package: opt-in observed without container recreation; revocation observed without container recreation; both candidate and previous-image recreation preserve only the current host authorization state; handled and boot recovery do not create or re-arm a marker; a failed producer remains disarmed; removal leaves the unit absent/inactive, the feed invalid, global debug zero, and no dedicated logger channel or open descriptor; and a subsequent public update still refuses any residual service or host marker. Offline updater and disposable Docker evidence can qualify the mechanics, but installed removal, boot recovery, and logger restoration remain live owner gates.

### Updater changes on 641890

A public update on 641890 may replace the host updater with a different one only when the release's updater declares the same `RECOVERY_CONTRACT` as the installed one, so either can recover an interrupted job. Raise the number when an older updater could no longer read or restore the newer one's journal or backups; such a release needs the reviewed host reapply first. Updaters up to rc.1.1 require byte-identical files, so moving one of them to a release with a changed updater also needs that reapply once.

### Separate recovery procedure for the existing 641890 EchoLink authority

Recovery of the authority that failed during the Dec 11 rollback is not part of a private candidate install. Preserve the failed unit status, bounded journal extract, updater job status/transaction, rollback backup, both image identities, current Compose model, and dedicated logger evidence before changing anything. Confirm the restored web image is healthy, Asterisk and reflector start times are unchanged, and no update or recovery worker is active. The owner must then review and authorize a migration that creates the exact dedicated directory bind above without granting authority.

After the reviewed bind is installed, keep the producer stopped and boot-disabled. Verify the source and container directory are root-owned and non-writable by group/other, contain no unexpected entries, and that host-side marker removal is immediately visible in the container. Separately verify global Asterisk debug is zero; the only eligible logger channel is `asr-echolink-session-641890`; its file is the trusted root-owned mode-0640 `/var/log/asterisk/asr-echolink-session-641890`; and no legacy sampler or competing producer is running. Only the owner may recreate the consumer, managed-logging, and producer opt-ins in that order and authorize a one-time service start. Acceptance requires active/boot-disabled state, zero restarts, a fresh node-641890 feed generated after the start boundary, the exact logger descriptor and module-only debug, and an observed clean stop that invalidates the feed and restores the logger/module debug state. On any mismatch, stop, preserve evidence, revoke the consumer marker, and leave the service disarmed. Do not queue a candidate, enable boot startup, merge, or release as part of this recovery.

Do not run a private update until these lifecycle requirements are accepted. Beta 8.9 qualification stays offline pending owner approval.
