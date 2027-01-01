# ASR talker authority migration (#451 / Netoholics #64)

ASR owns the originating station, incoming protocol, event timing and identity
provenance. Consumers may format, order, deduplicate and reconcile explicitly
identified hub relays; they must not replace a station with a directory guess,
driver direction marker, transport label or separate protocol-specific caller.

## Evidence and staged migration

- EchoLink: the official directory maps a number to its registered owner; it
  does not establish the caller of a temporary relay-assigned number. A
  session-aware ASR-owned producer must match driver evidence to unique channel
  identity and transmission intervals, reject ambiguity and direction markers,
  and preserve verified historical events across restart. Explicit outgoing
  connections need independently corroborated peer identity. Unknown remains
  unknown. Do not poll the blocking EchoLink node-table command.
- Digital: use ASR-owned incoming transmission evidence, preserve protocol and
  exact timing, reject explicit relay/outgoing/mismatched/unavailable evidence.
  Legacy evidence without explicit direction remains a compatibility risk
  requiring protocol-by-protocol qualification before tightening further.
- M17: replace dashboard-specific local and external origin reconstruction
  only after the ASR producer and upstream node transport expose equivalent
  authenticated origin evidence. Never remove a working overlay before parity.
- Deploy producer first, verify native and layered compatibility, then move
  both ASRPlus instances to the same published identity contract. Reject stale
  feeds and conflicting evidence. Retain rollback and avoid Asterisk restarts.

## Acceptance

Replay current and completed transmissions for AllStar, EchoLink, DMR, YSF,
P25, M17, NXDN, Zello, Beacon and Net Bridge where supported. Include outbound
and relay activity, overlapping or reused node IDs, unknown identity, missing
evidence, stale feed, restart and repeated keys. Compare the ASR authoritative
event with both dashboard cards, not just UI labels. Live protocol tests and
consumer migration remain required; offline fixtures do not constitute live
acceptance.

## Staged session producer (not activated)

The draft now includes a generic ASR session sampler
(`scripts/asr-echolink-session-identity.py --node NODE`) and PHP resolver
(`asrEchoLinkSessionTalker`) for each compatibility layer. The sampler reads
bounded driver log tails and a timed channel query, rejects conflicting
direction markers, and emits only session identity and timing into a
root-owned private runtime directory. The PHP resolver rejects wrong-node,
stale, ambiguous and malformed evidence and never falls back to a directory
owner. Tests exercise both halves offline.

Before wiring this into the published ASTAPI feed, qualify the trusted file
reader, package/service ownership, native and layered runtime paths, restart
continuity and load impact. Avoid simultaneous duplicate samplers. The
candidate uses a volatile session cache; durable verified historical identity
and outgoing peer corroboration still require qualification. Do not activate
or switch consumers until those gates pass.

## Local M17 ingress candidate

An opt-in ASTAPI path accepts a fresh ASR standard-bridge runtime source
only when its configured M17 node has one established connection and the
runtime identifies one online, linked, active source with a valid callsign
and native ingress timestamp. It does not overwrite another observed
origin. It is deliberately not enabled by default. External relay matching,
exact completion/re-key history parity, stale source handling under load
and consumer fallback retirement remain qualification gates. The legacy
dashboard overlays are not removed.

## External M17 relay candidate

The existing MasterHub receiver accepts bounded telemetry through a
restricted SSH account, dedicated to the 641890/1005 via 53430 route.
The opt-in ASR reader checks that account's ownership, file type,
permissions, size, freshness, exact configured route and a unique
matching current or completed relay interval. It publishes station and
protocol separately from the observed transport node. The raw collector
history is unchanged: provisional current identity never becomes a
completed transmission without independent completion evidence. No
new remote authentication path is introduced. Final history persistence,
receiver lifecycle packaging, live timing/load parity and consumer
migration must pass before activation.

## Completed M17 event retention

The external projection now promotes only independently corroborated
completed intervals to final history; current projections remain separate
from raw state. The normal ASR history writer retains confirmed rows, and
directory refresh preserves their origin instead of re-labeling the relay.
Native M17 re-key on the same transport is recognized by a changed ingress
start. Its inferred previous end is bounded by the next start; exact
release timing still needs native completed-event qualification. This
retention survives collector restart in the existing runtime history file,
not a host reboot. No opt-in flags are enabled by this change.

## Native sampler installation candidate

The release stages a single native systemd service and executable without
starting or enabling either. The existing general ASR configuration
directory on MasterHub is group-writable; therefore activation flags live
in a separate root-owned non-writable /etc/asr-talker-authority directory.
The manually qualified session service needs a root-owned session.conf
with ASR_NODE set to the actual node, a trusted activation marker, and the
existing bounded driver log. No log settings or legacy collectors are
changed by installation. Rollback to a release without this unit stops and
removes the sampler. Layered/container support, installed rollback testing,
exclusive legacy handoff and live CPU/AMI latency qualification are still
required. Do not create extra test VMs.

Rollback to a release lacking a given authority implementation quarantines
its activation marker under a unique `.retired-*` filename before switching
live code. Supported M17 markers and session configuration are preserved. Native rollback always quarantines the EchoLink authority and session-since markers and stops the native session service before switching code, even when the target supports it. A
quarantined marker is never re-armed automatically, even if rollback fails;
review the retained evidence, qualify the producer, and explicitly opt in
again. Reinstallation alone must not reactivate an unsupported producer.

## Existing Docker node qualification transport

The staged transport is restricted to the existing personal 641890 container pair. It reuses the native resolver without replacing the PHP pipeline or enabling any authority marker. The packaged modules are qualification tools, not an installed or enabled host service. The container writer requires a root-owned opt-in marker, a fresh node-bound feed, and a trusted output directory; it atomically replaces the feed and rechecks the marker before publication. No Docker socket is mounted in the web container. Disabled or failed publication never advances producer state; consumers reject stale feed data. No activation is implied by packaging or a passing build. Permanent host-service installation, exclusive handoff, rollback across an actual layered update, and exact-head live tests remain explicit qualification requirements.

The optional foreground qualification command requires an explicit 1–240 second window and an already trusted container activation marker; it stops at disarm or publication failure. It does not set markers, change logger settings, start a service, or install a host component.

### Proposed manual Docker host service (not installed)

The dedicated 641890 host unit requires both the trusted host marker `echolink-docker-service-641890-enabled` and the trusted existing web-container authority marker. The launcher checks the expected Asterisk debug channel before publication, rejects concurrent service instances via a private runtime lock, and stops on disarm, failure or termination. The unit has boot-enable wiring for use only after installed qualification, and does not automatically restart. Installation never enables the unit. Disable boot activation before removal. It does not create either marker or configure logging. A privileged administrator must use the inactive-only installer from a separately verified root-owned package to install the four modules in `/usr/local/libexec/asr-echolink-docker-641890` and the disabled unit, and qualify the exact installed source before activating it. Each container's probes share one long-lived `docker exec -i` channel instead of a fresh `docker exec` per probe (about six per second before); every request still runs as its own process with the same argv, default user, stdin and 3 s deadline, a failed or timed-out request kills the channel and raises the same error, and nothing is retried. Both updated foreground and service launchers use the same host-root-owned private producer lock. Active foreground qualification now requires administrator authentication; disabled-mode probes remain read-only. Preserve the lock directory for the host boot lifetime so service stop cannot replace the locked inode. Stop and verify the absence of earlier unmodified qualification runners and legacy samplers before enabling this service. For rollback, stop the service first, remove the two activation markers and volatile feed, verify logger ownership and restore prior logging settings, then remove the service and only its dedicated installed files. The generic updater does not yet manage this host unit; installed rollback and reboot/re-key acceptance remain pending. No activation is authorized by this packaging change.

The manual installer refuses existing destinations, active service/markers, and an untrusted package. It records file hashes and removes only its dedicated unchanged inventory; an install failure cleans its own partial files and a failed removal reload restores the unit. It never starts a service, changes a marker, adjusts logging or upgrades a container. Run it only from a separately verified root-owned release directory with administrator authentication. Filesystem round-trip and injected reload failure tests use isolated temporary directories, not the host systemd manager. Actual installed service and updater rollback qualification remain open.

The generic public-release updater continues to refuse a 641890 update while any dedicated service installation or host marker exists. A separate administrator-only private-candidate path may retain the installed service only when its unit and all four program files are byte-identical to the verified candidate, both trusted markers are unchanged, boot activation is disabled, and the service is active before the transaction. That path durably records the authority state before stopping it, uses the normal complete volume/helper/image rollback transaction, restores a fresh identity feed after candidate health, and restores the authority after handled or boot-time rollback. It cannot be reached through the browser or host broker. The manual installer still requires a byte-identical installed updater, holds the maintenance lock, and rejects pending update or recovery jobs. Do not bypass either boundary or install manually.

The Docker host candidate now disarms its trusted host marker and invalidates the cached container feed on producer exceptions or abnormal systemd termination, while retaining consumer authority selection to avoid implicit fallback. Failure cleanup uses the shared producer lock and emits critical journal alerts. Installed remote administrator delivery, actual legacy retirement, and failure/reboot qualification remain outstanding; the unit is boot-enable capable but must remain disabled until installed qualification.

Completed Last Talker history is stored under the existing durable ASR state directory (native disk or existing layered state volume). On first start, the old volatile history is imported once, retaining original TX timestamps. Current Talker and live status remain volatile; finalized history is retained even when session evidence is unavailable. A bounded Docker startup grace waits for the already-existing pair without starting or replacing containers. Actual reboot and legacy producer handoff remain acceptance gates.

The Docker host candidate supports optional failure email through a host-managed SMTP relay at 127.0.0.1:25. A root-owned mode-0600 file /etc/asr-talker-authority/echolink-docker-service-641890-alert-recipient must contain one administrator-provisioned address. The failure hook submits only a generic node/service alert, has an eight-second outer timeout, never sends on normal stop, and records a critical journal message if remote notification is unavailable. No relay or recipient is provisioned by ASR. Relay acceptance is not proof of inbox delivery; actual notification qualification remains required.

The Docker host service refuses activation until a root-owned mode-0600 node-scoped legacy inventory exists at /etc/asr-talker-authority/echolink-docker-service-641890-legacy.json. Schema: {"node":"641890","reviewed":true,"hostLegacyUnits":["legacy-echolink.service"]}. The example unit is illustrative, not a discovered unit. A reviewed empty list is valid only after the operator has verified no host legacy producer exists. Every listed canonical service must be persistently masked and inactive at startup; aliases, runtime-only masks and unverified inventories fail closed. This is a host-systemd guard, not proof that unmanaged, container or ASRPlus legacy producers are absent. Actual discovery, retirement and witnessed handoff remain mandatory before activation.

After discovery and operator review, the exact installed package installer may be invoked with prepare-legacy-handoff while both the service and consumer are disarmed. It resolves all reviewed host units before mutation, disables and masks only those canonical units, verifies retirement, and never starts the new tracker. An unmaskable unit blocks activation; no legacy unit is automatically restored. Do not use the example inventory without discovery.

### Proposed managed logging lifecycle for the existing personal Docker pair

A distinct trusted host opt-in file `echolink-docker-service-641890-manage-logging` (root-owned, regular, non-writable by group/other, containing `1` and newline) delegates exclusive control of the existing dedicated temporary logger and `chan_echolink.c` module debug level. The ordinary host activation marker and existing trusted consumer marker are still required; the service does not create either marker or start/recreate containers. Boot preparation waits up to 60 seconds for the existing pair, opted-in fresh node-bound ASTAPI and responsive Asterisk CLI. It requires global debug level zero; it never enables global debug or edits Asterisk configuration. It opens or creates only a trusted root-owned mode-0640 dedicated log at `/var/log/asterisk/asr-echolink-session-641890` (no `.log` suffix, intentionally outside the observed package `*.log`, `queue_log`, `mmlog` rotation pattern), adds the dedicated channel when absent, verifies the exact open descriptor, and sets only module debug. Unexpected logger configuration or unauthorized state fails closed.

While running, check the exact logger before every feed publication, and file size every ten seconds. At 1 MiB, rotate only the dedicated file when no EchoLink channel is present, retaining one prior generation; if a channel remains active at 2 MiB, fail closed rather than rotate under it. These are sampled thresholds, not a filesystem quota. A caller arriving in the short rotation gap may remain Unknown until a fresh independently verified session. The transport reads both generations through bounded pinned regular root-owned descriptors and rejects unsafe files. A package-wide logger reload that removes the dedicated channel can recover once per 60 seconds, only after consecutive recognized CLI listings show the channel absent, with authorized managed logging, global debug zero, and a trusted existing log below the hard threshold. Invalidate the feed before reopening and verifying the channel. Reset cached session evidence and reject session UIDs at or before the recovery second, so an existing caller may display Unknown until reconnect. A transient uncertain logger read invalidates the identity feed immediately and permits at most three bounded read-only rechecks. Resume only after fresh proof of the exact existing logger and global debug zero, clearing previous session evidence and advancing the evidence boundary. Two consecutive recognized absent listings permit the existing guarded repair; a conflicting logger, repeated loss, exhausted uncertainty, unsafe files, missing consumer marker, or other producer failure disarms the host marker and invalidates the feed. The pre-mutation maintenance check must also pass before resuming publication. The one exception: when the fixed Asterisk container is proven stopped or started again (watched for up to 15 seconds), the feed stays invalidated, the service waits up to 120 seconds for the pair to be ready and resumes with a new evidence boundary; a container that is not ready in time, or more than three such restarts in ten minutes, fails closed. A probe or publish that cannot be completed (timeout, failed command, unproven but correctly configured logger) is also not a conflict: the feed stays invalidated and the service retries with pauses of up to 30 seconds and a new evidence boundary, failing closed only after 15 minutes without a publication. Conflicting loggers, global debug, permission and trust failures are never retried this way. No other auto-restart or implicit legacy fallback. Separately, a host watchdog timer restarts a service that has failed (never one stopped on purpose, disabled, or under an update hold) about once a minute, including after a reboot. Normal managed shutdown invalidates the feed and restores the dedicated logger/module debug state to off. An administrator must review/remove the managed opt-in marker before removing the installed service or updating the web container.

This is a proposed source-only lifecycle, not authority to enable boot startup on 641890 or any hub. Existing-container boot, actual logger rotation and logrotate interactions, exact installed service, recovery and owner acceptance must qualify before enabling the unit. Recreating the web container still requires the existing updater/installer handoff; neither this service nor boot waiting recreates it. Do not reboot the shared development host with unrelated active VMs.
